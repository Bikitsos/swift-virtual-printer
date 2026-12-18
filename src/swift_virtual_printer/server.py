"""Raw TCP (JetDirect / port 9100) print server."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QHostAddress, QNetworkInterface, QTcpServer, QTcpSocket

from . import APP_NAME, __version__
from .classify import ReceiptRule, remove_lines
from .escpos import Cut, EscPosParser, elements_to_lines
from .fiscal import (
    COPY_HEADER, FiscalSettings, SignResult, build_doc, insert_signature, issue_z, replace_signature, sign_document,
)
from .forward import NETWORK, ForwardTarget, forward_async
from .logo import ESC_INIT, LogoSettings, bitmap_to_escpos, inject, load_logo
from .render import PdfRenderer

log = logging.getLogger(__name__)

MAX_JOB_BYTES = 64 * 1024 * 1024
DLE_EOT = b"\x10\x04"
STATUS_ONLINE = b"\x12"
# GS V 66 0: feed to the cutter position, then partial cut.
AUTO_CUT = b"\x1dV\x42\x00"
SUBFOLDERS = ("bin", "pdf", "json", "final")
# One fiscal device call at a time: new receipts, re-signing and the Z must not interleave.
_FISCAL_LOCK = threading.RLock()
# Unsigned receipts of this many days are re-signed automatically when the fiscal device is back.
RESIGN_DAYS = 31
RESIGN_INTERVAL_MS = 60 * 1000


def misc_dir_for(receipts_dir: Path) -> Path:
    """Unmarked documents go to a `misc` folder next to the receipts folder."""
    return receipts_dir.parent / "misc"


def zreports_dir_for(receipts_dir: Path) -> Path:
    """Z reports go to a `zreports` folder next to the receipts folder."""
    return receipts_dir.parent / "zreports"


class PrintServer(QObject):
    job_saved = Signal(Path)
    fiscal_failed = Signal(str, str)  # job name, error
    fiscal_warning = Signal(str)
    resign_finished = Signal(int, int, str, bool)  # signed, not signed, last error, started by the user
    _signed = Signal(object, str, object)

    def __init__(
        self,
        host: str,
        port: int,
        output_dir: Path,
        paper_mm: float,
        paper_dots: int,
        idle_timeout: float,
        forward_target: ForwardTarget | None = None,
        logo: LogoSettings | None = None,
        auto_cut: bool = False,
        clean_jobs: bool = True,
        receipt_rule: ReceiptRule | None = None,
        zreport_rule: ReceiptRule | None = None,
        fiscal_sign: FiscalSettings | None = None,
        fiscal_z: FiscalSettings | None = None,
        misc_remove: tuple[str, ...] = (),
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.host = host
        self.port = port
        self.output_dir = output_dir
        self.paper_mm = paper_mm
        self.paper_dots = paper_dots
        self.idle_ms = int(idle_timeout * 1000)
        self.forward_target = forward_target or ForwardTarget()
        self.logo = logo or LogoSettings()
        self.auto_cut = auto_cut
        self.clean_jobs = clean_jobs
        self.receipt_rule = receipt_rule or ReceiptRule()
        # None (or an empty pattern) disables Z report detection.
        self.zreport_rule = zreport_rule if zreport_rule and zreport_rule.pattern else None
        # Fiscal device (RESTful API) used to sign receipts before printing; None = no signing.
        self.fiscal_sign = fiscal_sign
        # Fiscal device used to issue the daily Z when the POS prints a Z report; None = off.
        self.fiscal_z = fiscal_z
        # Printed lines containing any of these texts are removed from misc (non-fiscal) documents.
        self.misc_remove = tuple(p for p in misc_remove if p.strip())
        self._fiscal = fiscal_sign or fiscal_z
        self._resign_busy = False
        # Set when a receipt printed unsigned; cleared once a re-sign run leaves nothing pending.
        self._maybe_pending = True
        self._resign_timer = QTimer(self)
        self._resign_timer.setInterval(RESIGN_INTERVAL_MS)
        self._resign_timer.timeout.connect(lambda: self._maybe_pending and self.resign())
        self._signed.connect(self._finish)
        self._logo_bytes = b""
        self.renderer = PdfRenderer(paper_mm, paper_dots)
        self._counter = 0
        self._server = QTcpServer(self)
        self._server.newConnection.connect(self._on_new_connection)

    def start(self) -> None:
        if self._forwards_to_self():
            raise RuntimeError(f"Forward target {self.forward_target} is this virtual printer (would loop)")
        if self.logo.enabled:
            try:
                bitmap = load_logo(self.logo, self.paper_dots)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
            self._logo_bytes = bitmap_to_escpos(bitmap)
            log.info("Adding logo %s (%dx%d dots) to every job", Path(self.logo.path).name, bitmap.width, bitmap.height)
        self._make_dirs()
        if not self._server.listen(QHostAddress(self.host), self.port):
            raise RuntimeError(f"Cannot listen on {self.host}:{self.port}: {self._server.errorString()}")
        log.info("Listening on %s:%d, saving receipts to %s", self.host, self.port, self.output_dir.resolve())
        log.info("Receipt rule: %s; other jobs are saved to %s without logo", self.receipt_rule, self.misc_dir.resolve())
        if self.zreport_rule:
            log.info("Z report rule: %s; saved to %s without logo", self.zreport_rule, self.zreports_dir.resolve())
        if self.forward_target.enabled:
            log.info("Forwarding jobs to %s", self.forward_target)
        if self.auto_cut:
            log.info("Adding a paper cut to jobs that have none")
        if self.fiscal_sign:
            log.info("Signing receipts with the fiscal device at %s", self.fiscal_sign)
            self._resign_timer.start()
        if self.fiscal_z:
            log.info("Issuing the fiscal Z when the POS prints a Z report (%s)", self.fiscal_z)
        if self.misc_remove:
            log.info("Removing lines containing %s from other documents", ", ".join(map(repr, self.misc_remove)))

    @property
    def misc_dir(self) -> Path:
        return misc_dir_for(self.output_dir)

    @property
    def zreports_dir(self) -> Path:
        return zreports_dir_for(self.output_dir)

    def _make_dirs(self) -> None:
        for root in (self.output_dir, self.misc_dir, self.zreports_dir):
            for name in SUBFOLDERS:
                (root / name).mkdir(parents=True, exist_ok=True)

    def _forwards_to_self(self) -> bool:
        target = self.forward_target
        if target.kind != NETWORK or target.port != self.port:
            return False
        if target.host.lower() == "localhost":
            return True
        address = QHostAddress(target.host)
        return address.isLoopback() or address in QNetworkInterface.allAddresses()

    def stop(self) -> None:
        self._resign_timer.stop()
        if self._server.isListening():
            self._server.close()
            log.info("Stopped listening on %s:%d", self.host, self.port)

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            self._accept(self._server.nextPendingConnection())

    def _accept(self, sock: QTcpSocket) -> None:
        peer = f"{sock.peerAddress().toString()}:{sock.peerPort()}"
        log.info("Connection from %s", peer)
        buffer = bytearray()
        finished = False

        # Some clients keep the socket open after sending; treat inactivity as end of job.
        timer = QTimer(sock)
        timer.setSingleShot(True)
        timer.setInterval(self.idle_ms)
        timer.timeout.connect(lambda: sock.disconnectFromHost())

        def on_ready_read() -> None:
            chunk = sock.readAll().data()
            if not chunk:
                return
            if len(buffer) + len(chunk) > MAX_JOB_BYTES:
                log.warning("Job from %s exceeds %d bytes, dropping connection", peer, MAX_JOB_BYTES)
                buffer.clear()
                sock.abort()
                return
            buffer.extend(chunk)
            # Answer real-time status requests so drivers that poll the printer don't stall.
            for _ in range(chunk.count(DLE_EOT)):
                sock.write(STATUS_ONLINE)
            timer.start()

        def on_disconnected() -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            on_ready_read()
            timer.stop()
            sock.deleteLater()
            self._process(bytes(buffer), peer)

        sock.readyRead.connect(on_ready_read)
        sock.disconnected.connect(on_disconnected)
        timer.start()

    def _process(self, data: bytes, peer: str) -> None:
        if not data.strip(b"\0"):
            log.info("Empty job from %s ignored", peer)
            return
        self._counter += 1
        received = datetime.now()
        stem = f"job_{received:%Y%m%d_%H%M%S}_{self._counter:04d}"
        self._make_dirs()

        received_parser = EscPosParser(self.paper_dots)
        received_elements = received_parser.parse(data)
        received_lines = elements_to_lines(received_elements)
        receipt = False
        removed_lines: list[str] = []
        if self.zreport_rule and self.zreport_rule.matches(received_lines):
            # Z reports are checked first and never get the logo.
            root, category = self.zreports_dir, "zreport"
            printed = self.zreport_rule.strip(data)
            if self.receipt_rule.pattern and self.receipt_rule.matches(received_lines):
                printed = self.receipt_rule.strip(printed)
        elif self.receipt_rule.matches(received_lines):
            # Marked receipts: drop the marker line (the logo is added below).
            receipt = True
            root, category = self.output_dir, "receipt"
            printed = self.receipt_rule.strip(data)
        else:
            root, category = self.misc_dir, "misc"
            printed, removed_lines = remove_lines(data, self.misc_remove, self.paper_dots)
            if removed_lines:
                log.info("Removed %d line(s) from %s: %s", len(removed_lines), stem, "; ".join(removed_lines))

        # Jobs from plain-text drivers (e.g. Windows "Generic / Text Only") don't reset the printer and can
        # leave the last line unprinted in its buffer, which then spoils the next job and blocks the cut.
        reset_added = self.clean_jobs and not printed.startswith(ESC_INIT)
        if reset_added:
            printed = ESC_INIT + printed
        if receipt and self._logo_bytes:
            printed = inject(printed, self._logo_bytes)
        line_end_added = self.clean_jobs and received_parser.unterminated
        if line_end_added:
            printed += b"\n"
        cut_added = self.auto_cut and not any(isinstance(e, Cut) for e in received_elements)
        if cut_added:
            printed += AUTO_CUT

        bin_path = root / "bin" / f"{stem}.bin"
        # bin/ and pdf/ keep the job as received; final/ holds exactly what goes to the real printer.
        bin_path.write_bytes(data)
        job = {
            "stem": stem, "peer": peer, "received": received, "data": data, "printed": printed,
            "received_elements": received_elements, "root": root, "category": category, "receipt": receipt,
            "reset_added": reset_added, "line_end_added": line_end_added, "cut_added": cut_added,
            "removed_lines": removed_lines,
        }
        if receipt and self.fiscal_sign:
            doc = build_doc(elements_to_lines(EscPosParser(self.paper_dots).parse(printed)))
            settings = self.fiscal_sign
            log.info("Signing %s with the fiscal device...", stem)
            self._run_fiscal(job, doc, lambda: sign_document(settings.host, settings.port, doc), "sign")
        elif category == "zreport" and self.fiscal_z:
            log.info("Issuing the fiscal Z (daily zeroset) for %s...", stem)
            self._run_fiscal(job, "", self.make_z, "z")
        else:
            if category == "zreport":
                log.info("Z report %s received; automatic fiscal Z is off (Settings > Fiscal device)", stem)
            self._finish(job, "", None)

    def _run_fiscal(self, job: dict, doc: str, call, kind: str) -> None:
        """Run a fiscal device call in the background, then finish the job on the main thread."""
        stem = job["stem"]

        def run() -> None:
            try:
                with _FISCAL_LOCK:
                    result = call()
            except Exception as exc:  # never lose the job because the fiscal call crashed
                result = SignResult(False, error=f"Fiscal call failed: {exc}", kind=kind)
            try:
                self._signed.emit(job, doc, result)
            except RuntimeError:  # server was stopped and deleted meanwhile (settings applied)
                log.error("Print service restarted during the fiscal call for %s; the job was not printed", stem)

        threading.Thread(target=run, name=f"fiscal-{stem}", daemon=True).start()

    # -- re-signing receipts that printed without a fiscal signature ------------

    def make_z(self) -> SignResult:
        """Sign pending receipts first (so they are part of this Z), then issue the fiscal Z."""
        settings = self._fiscal
        if settings is None:
            return SignResult(False, error="Fiscal device not set up", kind="z")
        with _FISCAL_LOCK:
            pending = self._pending()
            if pending:
                log.info("Signing %d pending receipt(s) before the Z...", len(pending))
                signed, failed, error = self._resign_locked(pending, False)
                if failed:
                    message = f"{failed} receipt(s) could not be signed before the Z and will not be in it: {error}"
                    log.warning("%s", message)
                    self._emit(self.fiscal_warning, message)
            return issue_z(settings.host, settings.port)

    def resign(self, jobs: list[tuple[Path, str]] | None = None, print_after: bool = False) -> bool:
        """Sign unsigned receipts (and retry failed Zs) in the background; all pending receipts when jobs is None.

        Returns False when the fiscal device isn't set up or a run is already going.
        """
        if self._fiscal is None or self._resign_busy:
            return False
        self._resign_busy = True
        manual = jobs is not None

        def run() -> None:
            signed = failed = 0
            error = ""
            try:
                with _FISCAL_LOCK:
                    items = self._pending() if jobs is None else self._items(jobs)
                    if items:
                        signed, failed, error = self._resign_locked(items, print_after)
                if jobs is None and not failed:
                    self._maybe_pending = False
            except Exception as exc:  # report instead of killing the thread silently
                log.exception("Re-signing failed")
                error = str(exc)
            finally:
                self._resign_busy = False
            if manual or signed or failed:
                self._emit(self.resign_finished, signed, failed, error, manual)

        threading.Thread(target=run, name="resign", daemon=True).start()
        return True

    def _emit(self, signal, *args) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:  # server deleted meanwhile (settings applied)
            pass

    @staticmethod
    def _read_record(root: Path, stem: str) -> dict:
        return json.loads((root / "json" / f"{stem}.json").read_text(encoding="utf-8"))

    def _pending(self) -> list[tuple[Path, str, str, str]]:
        """Unsigned receipts of the last RESIGN_DAYS days, oldest first, as (root, stem, kind, doc)."""
        items = []
        for day in range(RESIGN_DAYS - 1, -1, -1):
            prefix = f"job_{datetime.now() - timedelta(days=day):%Y%m%d}_"
            for path in sorted((self.output_dir / "json").glob(f"{prefix}*.json")):
                try:
                    text = path.read_text(encoding="utf-8")
                    if '"signed": false' not in text:
                        continue
                    record = json.loads(text).get("fiscal") or {}
                except (OSError, ValueError):
                    continue
                if record.get("type", "sign") == "sign" and not record.get("signed") and record.get("doc"):
                    items.append((self.output_dir, path.stem, "sign", record["doc"]))
        return items

    def _items(self, jobs: list[tuple[Path, str]]) -> list[tuple[Path, str, str, str]]:
        items = []
        for root, stem in jobs:
            try:
                record = self._read_record(root, stem).get("fiscal") or {}
            except (OSError, ValueError):
                continue
            if record and not record.get("signed"):
                kind = record.get("type", "sign")
                if kind == "z" or record.get("doc"):
                    items.append((root, stem, kind, record.get("doc", "")))
        # Receipts first, so they are part of the Z when both are retried together.
        return sorted(items, key=lambda item: item[2] == "z")

    def _resign_locked(self, items, print_after: bool) -> tuple[int, int, str]:
        """Sign the items one by one (fiscal lock held); stops at the first failure. Returns (signed, failed, error)."""
        settings = self._fiscal
        signed = 0
        for index, (root, stem, kind, doc) in enumerate(items):
            try:
                if (self._read_record(root, stem).get("fiscal") or {}).get("signed"):
                    continue  # signed meanwhile
            except (OSError, ValueError):
                continue
            if kind == "z":
                result = self.make_z()
            else:
                result = sign_document(settings.host, settings.port, doc)
            if not result.ok:
                log.warning("Re-signing %s failed: %s", stem, result.error)
                return signed, len(items) - index, result.error
            try:
                final = self._apply_signature(root, stem, doc, result, copy=print_after)
            except (OSError, ValueError) as exc:
                log.error("Signed %s (%s) but could not update its files: %s", stem, result.signature, exc)
                continue
            signed += 1
            log.info("Re-signed %s: %s (Z %s)", stem, result.signature, result.z_no)
            if print_after and self.forward_target.enabled:
                forward_async(self.forward_target, final, f"{stem} (copy, signed)")
        return signed, 0, ""

    def _apply_signature(self, root: Path, stem: str, doc: str, result: SignResult, copy: bool = False) -> bytes:
        """Put the new signature into the job's final bytes, final PDF and JSON; returns the bytes to print."""
        final_bin = root / "final" / f"{stem}.bin"
        final = replace_signature(final_bin.read_bytes(), result, self.paper_dots)
        final_bin.write_bytes(final)
        elements = EscPosParser(self.paper_dots).parse(final)
        PdfRenderer(self.paper_mm, self.paper_dots).render(elements, root / "final" / f"{stem}.pdf")
        record = self._read_record(root, stem)
        previous = record.get("fiscal") or {}
        fiscal_record = result.as_record(doc)
        fiscal_record["resigned"] = datetime.now().isoformat(timespec="seconds")
        fiscal_record["first_error"] = previous.get("error")
        if copy:
            fiscal_record["copies_printed"] = previous.get("copies_printed", 0) + 1
        record["fiscal"] = fiscal_record
        lines = elements_to_lines(elements)
        record["line_count"] = len(lines)
        record["lines"] = {f"line_{i:03d}": text for i, text in enumerate(lines, 1)}
        (root / "json" / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return inject(final, COPY_HEADER) if copy else final

    def _finish(self, job: dict, doc: str, result: SignResult | None) -> None:
        stem, peer, data, root, category = job["stem"], job["peer"], job["data"], job["root"], job["category"]
        printed = job["printed"]
        if result is not None:
            what = "Fiscal Z" if result.kind == "z" else "Fiscal signing"
            if result.ok:
                log.info("%s for %s: %s (Z %s)%s", what, stem, result.signature, result.z_no,
                         f" - {result.note}" if result.note else "")
                if result.kind == "sign" and self._maybe_pending:
                    self.resign()  # the fiscal device is back: sign the receipts that printed without signature
            else:
                log.warning("%s of %s failed: %s", what, stem, result.error)
                self.fiscal_failed.emit(stem, f"{what}: {result.error}")
                self._maybe_pending = True
            printed = insert_signature(printed, result, self.paper_dots)

        pdf_path = root / "pdf" / f"{stem}.pdf"
        json_path = root / "json" / f"{stem}.json"
        final_bin = root / "final" / f"{stem}.bin"
        final_pdf = root / "final" / f"{stem}.pdf"
        final_bin.write_bytes(printed)
        if self.forward_target.enabled:
            forward_async(self.forward_target, printed, stem)

        try:
            elements = EscPosParser(self.paper_dots).parse(printed)
            lines = elements_to_lines(elements)
            record = {
                "job": stem,
                "category": category,
                "received": job["received"].isoformat(timespec="seconds"),
                "client": peer,
                "size_bytes": len(data),
                "paper_mm": self.paper_mm,
                "app": f"{APP_NAME} {__version__}",
                "files": {
                    "bin": f"bin/{stem}.bin",
                    "pdf": f"pdf/{pdf_path.name}",
                    "final_bin": f"final/{final_bin.name}",
                    "final_pdf": f"final/{final_pdf.name}",
                },
                "logo": Path(self.logo.path).name if job["receipt"] and self._logo_bytes else None,
                "fiscal": result.as_record(doc) if result is not None else None,
                "cut_added": job["cut_added"],
                "printer_reset_added": job["reset_added"],
                "line_end_added": job["line_end_added"],
                "removed_lines": job["removed_lines"],
                "line_count": len(lines),
                "lines": {f"line_{i:03d}": text for i, text in enumerate(lines, 1)},
            }
            json_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

            self.renderer.render(job["received_elements"], pdf_path)
            if self.renderer.render(elements, final_pdf):
                label = {"receipt": "Receipt", "zreport": "Z report"}.get(category, "Document")
                log.info("%s from %s (%d bytes) -> %s", label, peer, len(data), stem)
                self.job_saved.emit(final_pdf)
            else:
                log.info("Job from %s (%d bytes) had nothing printable", peer, len(data))
        except Exception:
            log.exception("Failed to process job from %s", peer)

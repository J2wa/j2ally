"""Qt Partnership Meeting workspace: dossier, pre-meeting battlecard, commitments & follow-up email."""
from __future__ import annotations

import json
from pathlib import Path
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .core import CoachError, MAX_CONTEXT, read_context, safe_error
from .logo import AcesLoadingBadge
from .partnership import (
    ACES_COMPANY_TEMPLATE,
    PARTNERSHIP_TYPES,
    PartnershipContext,
    export_partnership_markdown,
    generate_meeting_followup,
    generate_partnership_brief,
)
from .reading import RichAnswer
from .transport import Cancellation


class PartnershipBus(QObject):
    chunk = Signal(int, str, str)
    done = Signal(int, str, str)
    failed = Signal(int, str, str)
    imported = Signal(str, str)


class PartnershipPage(QWidget):
    """Executive Partnership Meeting workspace for Aces Intelligence and custom companies."""

    changed = Signal()
    launchLiveRequested = Signal()

    def __init__(self, get_config, get_language, get_session_data, transport, parent=None, refresh_config=None):
        super().__init__(parent)
        self.get_config = get_config
        self.get_language = get_language
        self.get_session_data = get_session_data
        self.transport = transport
        self.refresh_config = refresh_config
        self.closed = False
        self.epoch = 0
        self.active_kind: str | None = None
        self.cancel = Cancellation()
        self.commitments: list[dict] = []
        self.brief_markdown = ""
        self.followup_markdown = ""
        self.bus = PartnershipBus(self)
        self.bus.chunk.connect(self._on_chunk)
        self.bus.done.connect(self._on_done)
        self.bus.failed.connect(self._on_failed)
        self.bus.imported.connect(self._on_imported)

        self._build_ui()
        self.load_aces_template(silent=True)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 5, 0)
        root.setSpacing(12)

        # Header + top actions
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        heading = QLabel("Partnership Meeting Hub")
        heading.setObjectName("heading")
        subtitle = QLabel(
            "Prepare battlecards, track live commitments, run real-time partnership coaching, "
            "and draft grounded partner follow-up emails for your company."
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        title_col.addWidget(heading)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        self.loading_badge = AcesLoadingBadge("Generating…")
        header.addWidget(self.loading_badge)
        root.addLayout(header)

        actions = QHBoxLayout()
        self.launch_live_btn = QPushButton("Launch Live Partnership Mode →")
        self.launch_live_btn.setObjectName("primary")
        self.launch_live_btn.clicked.connect(self.launchLiveRequested.emit)
        self.template_btn = QPushButton("Load Aces Intelligence template")
        self.template_btn.clicked.connect(lambda: self.load_aces_template(silent=False))
        self.save_btn = QPushButton("Save partnership profile…")
        self.save_btn.clicked.connect(self.save_profile)
        self.load_btn = QPushButton("Load partnership profile…")
        self.load_btn.clicked.connect(self.load_profile)
        for btn in (self.launch_live_btn, self.template_btn, self.save_btn, self.load_btn):
            actions.addWidget(btn)
        actions.addStretch()
        root.addLayout(actions)

        self.status = QLabel("Fill in your company profile and partner brief, then launch Live Partnership Mode or generate a battlecard.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.status)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_dossier_tab()
        self._build_brief_tab()
        self._build_followup_tab()

    def _card(self, title: str, subtitle: str = ""):
        frame = QFrame()
        frame.setObjectName("card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        t = QLabel(title)
        t.setStyleSheet("font-size: 15px; font-weight: 700;")
        lay.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("muted")
            s.setWordWrap(True)
            lay.addWidget(s)
        return frame, lay

    def _build_dossier_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 8, 6, 6)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left: Your Company
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_card, left_lay = self._card(
            "Your Company Profile",
            "Facts, capabilities, and commercial red lines. ACES Ally never invents clients, revenue, or pricing approvals.",
        )
        form_l = QFormLayout()
        self.company_name = QLineEdit()
        self.company_name.setPlaceholderText("e.g. Aces Intelligence")
        form_l.addRow("Company name", self.company_name)
        left_lay.addLayout(form_l)

        left_lay.addWidget(QLabel("Capabilities, offerings & verified proof points"))
        self.company_profile = QPlainTextEdit()
        self.company_profile.setMinimumHeight(130)
        self.company_profile.setPlaceholderText("Describe products, services, differentiators, and verified customer results…")
        left_lay.addWidget(self.company_profile, 1)
        imp_co = QPushButton("Import company deck / doc (PDF / DOCX / TXT)")
        imp_co.clicked.connect(lambda: self._import_into("company_profile"))
        left_lay.addWidget(imp_co)

        left_lay.addWidget(QLabel("Commercial & legal guardrails (red lines)"))
        self.guardrails = QPlainTextEdit()
        self.guardrails.setMinimumHeight(95)
        self.guardrails.setPlaceholderText("Pricing floor, IP ownership, exclusivity limits, compliance requirements…")
        left_lay.addWidget(self.guardrails)
        left_scroll.setWidget(left_card)

        # Right: Partner & Deal Brief
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_card, right_lay = self._card(
            "Partner & Meeting Brief",
            "Who you are meeting, what partnership model you are exploring, and what success looks like.",
        )
        form_r = QFormLayout()
        self.partner_name = QLineEdit()
        self.partner_name.setPlaceholderText("e.g. Northstar Cloud Corp")
        self.partner_type = QComboBox()
        self.partner_type.addItems(PARTNERSHIP_TYPES)
        form_r.addRow("Partner company", self.partner_name)
        form_r.addRow("Partnership model", self.partner_type)
        right_lay.addLayout(form_r)

        right_lay.addWidget(QLabel("Partner background, stakeholders & priorities"))
        self.partner_brief = QPlainTextEdit()
        self.partner_brief.setMinimumHeight(130)
        self.partner_brief.setPlaceholderText("Paste partner research, attendee roles, pain points, RFP/proposal notes…")
        right_lay.addWidget(self.partner_brief, 1)
        imp_pa = QPushButton("Import partner brief / proposal (PDF / DOCX / TXT)")
        imp_pa.clicked.connect(lambda: self._import_into("partner_brief"))
        right_lay.addWidget(imp_pa)

        right_lay.addWidget(QLabel("Meeting goal & desired next steps"))
        self.meeting_goal = QPlainTextEdit()
        self.meeting_goal.setMinimumHeight(95)
        self.meeting_goal.setPlaceholderText("Agenda, pilot scope, target commitment or follow-up date…")
        right_lay.addWidget(self.meeting_goal)
        right_scroll.setWidget(right_card)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_scroll)
        splitter.setSizes([520, 520])
        layout.addWidget(splitter, 1)

        for field in (
            self.company_name,
            self.partner_name,
        ):
            field.textChanged.connect(lambda _=None: self.changed.emit())
        for edit in (self.company_profile, self.guardrails, self.partner_brief, self.meeting_goal):
            edit.textChanged.connect(self.changed.emit)
        self.partner_type.currentTextChanged.connect(lambda _=None: self.changed.emit())

        self.tabs.addTab(tab, "1. Company && Partner Dossier")

    def _build_brief_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 8, 6, 6)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        self.gen_brief_btn = QPushButton("Generate Pre-Meeting Battlecard")
        self.gen_brief_btn.setObjectName("primary")
        self.gen_brief_btn.clicked.connect(self.generate_brief)
        self.cancel_brief_btn = QPushButton("Cancel")
        self.cancel_brief_btn.setEnabled(False)
        self.cancel_brief_btn.clicked.connect(self.cancel_active)
        self.copy_brief_btn = QPushButton("Copy Markdown")
        self.copy_brief_btn.clicked.connect(self.copy_brief)
        bar.addWidget(self.gen_brief_btn)
        bar.addWidget(self.cancel_brief_btn)
        bar.addWidget(self.copy_brief_btn)
        bar.addStretch()
        layout.addLayout(bar)

        self.brief_view = RichAnswer()
        self.brief_view.key_first = False
        self.brief_view.text_size = 16
        self.brief_view.setPlaceholderText(
            "Click 'Generate Pre-Meeting Battlecard' to build an executive pitch, mutual synergy map, "
            "discovery questions, likely objections, and red-line guardrails grounded in your dossier."
        )
        layout.addWidget(self.brief_view, 1)
        self.tabs.addTab(tab, "2. Pre-Meeting Battlecard")

    def _build_followup_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 8, 6, 6)
        layout.setSpacing(10)

        # Commitments tracker card
        commit_card, commit_lay = self._card(
            "Live Commitments & Action Items",
            "Log commitments during the call; ACES Ally incorporates them into your follow-up email and report.",
        )
        add_row = QHBoxLayout()
        self.commitment_input = QLineEdit()
        self.commitment_input.setPlaceholderText("Add commitment or action item (e.g. Share API sandbox credentials by Friday)…")
        self.commitment_input.returnPressed.connect(self.add_commitment)
        self.commitment_owner = QComboBox()
        self.commitment_owner.addItems(["Aces Intelligence", "Partner", "Joint"])
        self.add_commit_btn = QPushButton("+ Add")
        self.add_commit_btn.clicked.connect(self.add_commitment)
        self.remove_commit_btn = QPushButton("Remove selected")
        self.remove_commit_btn.clicked.connect(self.remove_selected_commitment)
        add_row.addWidget(self.commitment_input, 1)
        add_row.addWidget(self.commitment_owner)
        add_row.addWidget(self.add_commit_btn)
        add_row.addWidget(self.remove_commit_btn)
        commit_lay.addLayout(add_row)

        self.commitment_list = QListWidget()
        self.commitment_list.setMaximumHeight(140)
        self.commitment_list.itemChanged.connect(self._sync_commitments)
        commit_lay.addWidget(self.commitment_list)
        layout.addWidget(commit_card)

        bar = QHBoxLayout()
        self.gen_followup_btn = QPushButton("Generate Summary && Follow-Up Email")
        self.gen_followup_btn.setObjectName("primary")
        self.gen_followup_btn.clicked.connect(self.generate_followup)
        self.cancel_followup_btn = QPushButton("Cancel")
        self.cancel_followup_btn.setEnabled(False)
        self.cancel_followup_btn.clicked.connect(self.cancel_active)
        self.copy_followup_btn = QPushButton("Copy Follow-Up")
        self.copy_followup_btn.clicked.connect(self.copy_followup)
        self.export_report_btn = QPushButton("Export Partnership Report…")
        self.export_report_btn.clicked.connect(self.export_report)
        for btn in (self.gen_followup_btn, self.cancel_followup_btn, self.copy_followup_btn, self.export_report_btn):
            bar.addWidget(btn)
        bar.addStretch()
        layout.addLayout(bar)

        self.followup_view = RichAnswer()
        self.followup_view.key_first = False
        self.followup_view.text_size = 16
        self.followup_view.setPlaceholderText(
            "After or during your partnership meeting, generate a grounded executive summary, "
            "action items table, open risks list, and ready-to-send partner follow-up email."
        )
        layout.addWidget(self.followup_view, 1)
        self.tabs.addTab(tab, "3. Commitments && Follow-Up")

    # ---------------- Data & Validation ----------------

    @property
    def busy(self) -> bool:
        return self.active_kind is not None

    def context(self) -> PartnershipContext:
        return PartnershipContext(
            company_name=self.company_name.text().strip() or "Aces Intelligence",
            company_profile=self.company_profile.toPlainText(),
            guardrails=self.guardrails.toPlainText(),
            partner_name=self.partner_name.text().strip(),
            partner_type=self.partner_type.currentText(),
            partner_brief=self.partner_brief.toPlainText(),
            meeting_goal=self.meeting_goal.toPlainText(),
        )

    def has_valid_context(self) -> bool:
        try:
            self.context().validate()
            return True
        except CoachError:
            return False

    def load_aces_template(self, silent: bool = False):
        self.company_name.setText(ACES_COMPANY_TEMPLATE["company_name"])
        self.company_profile.setPlainText(ACES_COMPANY_TEMPLATE["company_profile"])
        self.guardrails.setPlainText(ACES_COMPANY_TEMPLATE["guardrails"])
        if not self.meeting_goal.toPlainText().strip():
            self.meeting_goal.setPlainText(ACES_COMPANY_TEMPLATE["meeting_goal"])
        if not silent:
            self.status.setText("Loaded Aces Intelligence company template. Replace bracketed placeholders with verified facts.")
        self.changed.emit()

    def apply_theme_style(self, theme_name: str, family: str, reduced_motion: bool = False):
        for browser in (self.brief_view, self.followup_view):
            browser.theme = theme_name
            browser.family = family
            browser.render(browser.source)
        self.loading_badge.set_theme(theme_name)
        self.loading_badge.set_reduced_motion(reduced_motion)

    # ---------------- Commitments ----------------

    def add_commitment(self):
        text = self.commitment_input.text().strip()
        if not text:
            return
        owner = self.commitment_owner.currentText()
        item = QListWidgetItem(f"[{owner}] {text}")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, {"owner": owner, "text": text, "done": False})
        self.commitment_list.addItem(item)
        self.commitment_input.clear()
        self._sync_commitments()

    def remove_selected_commitment(self):
        row = self.commitment_list.currentRow()
        if row >= 0:
            self.commitment_list.takeItem(row)
            self._sync_commitments()

    def _sync_commitments(self, *_):
        items = []
        for i in range(self.commitment_list.count()):
            w = self.commitment_list.item(i)
            meta = dict(w.data(Qt.ItemDataRole.UserRole) or {})
            meta["done"] = w.checkState() == Qt.CheckState.Checked
            items.append(meta)
        self.commitments = items

    # ---------------- Generation ----------------

    def _set_busy(self, kind: str | None, label_text: str = ""):
        self.active_kind = kind
        running = kind is not None
        self.gen_brief_btn.setEnabled(not running)
        self.gen_followup_btn.setEnabled(not running)
        self.cancel_brief_btn.setEnabled(kind == "brief")
        self.cancel_followup_btn.setEnabled(kind == "followup")
        if running:
            self.loading_badge.start(label_text)
        else:
            self.loading_badge.stop()
        self.changed.emit()

    def generate_brief(self):
        if self.busy:
            return
        try:
            ctx = self.context()
            ctx.validate()
            config = self.get_config()
            if not config.has_ai_credential():
                raise CoachError("Add an API key or sign in with ChatGPT / Google in API & audio first.")
        except Exception as exc:
            self.status.setText(str(exc))
            return
        self.tabs.setCurrentIndex(1)
        self.brief_markdown = ""
        self.brief_view.render("Preparing pre-meeting battlecard…")
        self.epoch += 1
        epoch = self.epoch
        self.cancel = Cancellation()
        cancel = self.cancel
        lang = self.get_language()
        self._set_busy("brief", "Building battlecard…")
        provider_label = "ChatGPT / OpenAI" if config.is_openai() else "Gemini"
        self.status.setText(f"Generating grounded pre-meeting battlecard with {provider_label}…")

        def work():
            active_cfg = config

            def emit_chunk(txt):
                if not self.closed:
                    self.bus.chunk.emit(epoch, "brief", txt)

            try:
                if self.refresh_config is not None:
                    active_cfg = self.refresh_config(active_cfg)
                result = generate_partnership_brief(
                    active_cfg,
                    ctx,
                    emit_chunk,
                    cancel=cancel,
                    transport=self.transport,
                    language=lang,
                )
                if not self.closed:
                    self.bus.done.emit(epoch, "brief", result)
            except Exception as exc:
                if not self.closed:
                    self.bus.failed.emit(
                        epoch, "brief",
                        safe_error(exc, active_cfg.google_key, active_cfg.active_secret(), active_cfg.deepgram_key),
                    )

        threading.Thread(target=work, daemon=True, name=f"partnership:brief:{epoch}").start()

    def generate_followup(self):
        if self.busy:
            return
        try:
            ctx = self.context()
            ctx.validate()
            config = self.get_config()
            if not config.has_ai_credential():
                raise CoachError("Add an API key or sign in with ChatGPT / Google in API & audio first.")
            transcript, notes, _answers = self.get_session_data()
            if not transcript and not self.commitments and not notes:
                raise CoachError("Capture a meeting transcript, add session notes, or log commitments first.")
        except Exception as exc:
            self.status.setText(str(exc))
            return
        self.tabs.setCurrentIndex(2)
        self.followup_markdown = ""
        self.followup_view.render("Drafting executive summary & partner follow-up email…")
        self.epoch += 1
        epoch = self.epoch
        self.cancel = Cancellation()
        cancel = self.cancel
        lang = self.get_language()
        commitments = list(self.commitments)
        self._set_busy("followup", "Drafting follow-up…")
        self.status.setText("Generating post-meeting summary and partner follow-up email…")

        def work():
            active_cfg = config

            def emit_chunk(txt):
                if not self.closed:
                    self.bus.chunk.emit(epoch, "followup", txt)

            try:
                if self.refresh_config is not None:
                    active_cfg = self.refresh_config(active_cfg)
                result = generate_meeting_followup(
                    active_cfg,
                    ctx,
                    list(transcript),
                    commitments,
                    list(notes),
                    emit_chunk,
                    cancel=cancel,
                    transport=self.transport,
                    language=lang,
                )
                if not self.closed:
                    self.bus.done.emit(epoch, "followup", result)
            except Exception as exc:
                if not self.closed:
                    self.bus.failed.emit(
                        epoch, "followup",
                        safe_error(exc, active_cfg.google_key, active_cfg.active_secret(), active_cfg.deepgram_key),
                    )

        threading.Thread(target=work, daemon=True, name=f"partnership:followup:{epoch}").start()

    def cancel_active(self):
        self.cancel.set()
        self.epoch += 1
        self._set_busy(None)
        self.status.setText("Partnership generation cancelled.")

    def _on_chunk(self, epoch: int, kind: str, text: str):
        if self.closed or epoch != self.epoch:
            return
        if kind == "brief":
            self.brief_markdown = text
            self.brief_view.render(text)
        else:
            self.followup_markdown = text
            self.followup_view.render(text)

    def _on_done(self, epoch: int, kind: str, text: str):
        if self.closed or epoch != self.epoch:
            return
        self._on_chunk(epoch, kind, text)
        self._set_busy(None)
        self.status.setText(
            "Pre-meeting battlecard ready. Review facts before the call."
            if kind == "brief"
            else "Follow-up summary & email ready. Verify dates and commitments before sending."
        )

    def _on_failed(self, epoch: int, kind: str, message: str):
        if self.closed or epoch != self.epoch:
            return
        self._set_busy(None)
        self.status.setText(message)

    # ---------------- Files & Clipboard ----------------

    def _file_dialog(self, save=False, title="Select file", filters="All files (*)"):
        method = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
        path, _ = method(self, title, "", filters, options=QFileDialog.Option.DontUseNativeDialog)
        return path

    def _import_into(self, attr: str):
        path = self._file_dialog(title="Import document", filters="Documents (*.pdf *.docx *.txt *.md)")
        if not path:
            return
        self.status.setText("Extracting document text…")

        def work():
            try:
                text = read_context(path)
                if not self.closed:
                    self.bus.imported.emit(attr, text)
            except Exception as exc:
                if not self.closed:
                    self.bus.imported.emit("error:" + attr, str(exc))

        threading.Thread(target=work, daemon=True, name="partnership:import").start()

    def _on_imported(self, attr: str, text: str):
        if attr.startswith("error:"):
            self.status.setText(text)
            return
        getattr(self, attr).setPlainText(text)
        self.status.setText("Imported document text. Review it before your meeting.")
        self.changed.emit()

    def save_profile(self):
        path = self._file_dialog(True, "Save partnership profile (no API keys)", "Partnership profile (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self.context().to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            self.status.setText("Partnership profile saved (contains no API keys).")
        except OSError as exc:
            self.status.setText(str(exc))

    def load_profile(self):
        path = self._file_dialog(title="Load partnership profile", filters="Partnership profile (*.json)")
        if not path:
            return
        try:
            file = Path(path)
            if file.stat().st_size > 2 * 1024 * 1024:
                raise CoachError("Profile too large.")
            ctx = PartnershipContext.from_dict(json.loads(file.read_text(encoding="utf-8")))
            self.company_name.setText(ctx.company_name)
            self.company_profile.setPlainText(ctx.company_profile)
            self.guardrails.setPlainText(ctx.guardrails)
            self.partner_name.setText(ctx.partner_name)
            idx = self.partner_type.findText(ctx.partner_type)
            if idx >= 0:
                self.partner_type.setCurrentIndex(idx)
            self.partner_brief.setPlainText(ctx.partner_brief)
            self.meeting_goal.setPlainText(ctx.meeting_goal)
            self.status.setText("Partnership profile loaded.")
            self.changed.emit()
        except Exception as exc:
            self.status.setText(str(exc)[:400])

    def copy_brief(self):
        QApplication.clipboard().setText(self.brief_markdown or self.brief_view.toPlainText())
        self.status.setText("Battlecard copied to clipboard.")

    def copy_followup(self):
        QApplication.clipboard().setText(self.followup_markdown or self.followup_view.toPlainText())
        self.status.setText("Follow-up summary & email copied to clipboard.")

    def export_report(self):
        path = self._file_dialog(True, "Export Partnership Meeting Report", "Markdown (*.md)")
        if not path:
            return
        try:
            transcript, _notes, answers = self.get_session_data()
            report = export_partnership_markdown(
                self.context(),
                self.brief_markdown,
                self.followup_markdown,
                self.commitments,
                transcript,
                answers,
            )
            Path(path).write_text(report, encoding="utf-8")
            self.status.setText("Partnership report exported to Markdown.")
        except OSError as exc:
            self.status.setText(str(exc))

    def shutdown(self):
        self.closed = True
        self.cancel.set()
        self.loading_badge.stop()

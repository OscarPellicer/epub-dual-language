from __future__ import annotations

from qt.core import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QCompleter,
    QSpinBox,
    QSizePolicy,
    QToolButton,
    Qt,
    QVBoxLayout,
    QWidget,
)

from calibre_plugins.epub_dual_language.config import PluginSettings


class CollapsibleSection(QWidget):
    """Compact disclosure section using the platform's native arrow indicator."""

    def __init__(self, title: str, parent=None, *, expanded: bool = False):
        super().__init__(parent)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.header = QToolButton(self)
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.header.setStyleSheet(
            "QToolButton { border: none; padding: 4px 2px; font-weight: 600; }"
        )
        self.header.setAutoRaise(True)
        self.content = QFrame(self)
        self.content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.content.setFrameShape(QFrame.Shape.StyledPanel)
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(10, 8, 10, 10)
        self.content.setVisible(expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.header)
        layout.addWidget(self.content)
        self.header.toggled.connect(self._set_expanded)

    def _set_expanded(self, expanded: bool) -> None:
        self.header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.content.setVisible(expanded)

    def setChecked(self, expanded: bool) -> None:
        self.header.setChecked(expanded)

    def isChecked(self) -> bool:
        return self.header.isChecked()


class RunDialog(QDialog):
    def __init__(
        self,
        settings: PluginSettings,
        available_inputs: tuple[str, ...] = ("EPUB",),
        available_outputs: tuple[str, ...] = ("EPUB",),
        parent=None,
        *,
        input_paths=None,
        model_catalog=(),
        catalog_status=None,
    ):
        super().__init__(parent)
        self._original_settings = settings
        self._input_paths = input_paths or {}
        self._model_catalog = {entry.id: entry for entry in model_catalog}
        self._catalog_status = catalog_status or (
            f"OpenRouter catalog loaded ({len(model_catalog):,} models); type to filter."
            if model_catalog
            else "Enter the model ID used by the selected provider."
        )
        self._analysis = None
        self.setWindowTitle("Create dual-language ebook")
        form = QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.source = QLineEdit(settings.source_language)
        self.target = QLineEdit(settings.target_language)
        self.model = QComboBox()
        self.model.setEditable(True)
        model_ids = [entry.id for entry in model_catalog]
        self.model.addItems(model_ids)
        if settings.model not in model_ids:
            self.model.addItem(settings.model)
        self.model.setCurrentText(settings.model)
        completer = QCompleter(model_ids, self.model)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.model.setCompleter(completer)
        self.reasoning = QComboBox()
        self.reasoning.addItem("Provider default", "provider-default")
        self.reasoning.setToolTip(
            "The lowest available reasoning level is recommended for book translation."
        )
        self.input_format = QComboBox()
        self.input_format.addItems(available_inputs)
        self.output_format = QComboBox()
        self.output_format.addItems(available_outputs)
        # A new run should preserve the selected book's format by default.
        # The saved preference is only a fallback when Calibre cannot output it.
        output_index = self.output_format.findText(self.input_format.currentText())
        if output_index < 0:
            output_index = self.output_format.findText(settings.output_format.upper())
        self.output_format.setCurrentIndex(max(0, output_index))
        self.layout_choice = QComboBox()
        self.layout_choice.addItems(["paragraph", "sentence"])
        self.layout_choice.setCurrentText(settings.layout)
        self.sentences = QSpinBox()
        self.sentences.setRange(1, 100)
        self.sentences.setValue(settings.sentences_per_unit)
        self.style = QComboBox()
        self.style.addItems(["italic", "muted", "italic-muted", "plain"])
        self.style.setCurrentText(settings.translation_style)
        self.notes = QCheckBox("Allow sparse translator notes")
        self.notes.setChecked(settings.translator_notes)
        self.dry_run = QCheckBox("Test mode (do not contact the API)")
        self.dry_run.setToolTip(
            "Create a marked sample EPUB without using credentials or making network requests."
        )
        self.sample = QSpinBox()
        self.sample.setRange(0, 1000000)
        self.sample.setSpecialValueText("Whole book")
        def pair(row, left_label, left_widget, right_label, right_widget):
            form.addWidget(QLabel(left_label), row, 0)
            form.addWidget(left_widget, row, 1)
            form.addWidget(QLabel(right_label), row, 2)
            form.addWidget(right_widget, row, 3)

        pair(0, "Source language (blank = Auto)", self.source, "Target language", self.target)
        pair(1, "Input format", self.input_format, "Output format", self.output_format)
        pair(2, "Model", self.model, "Optional sample limit", self.sample)
        self.model_status = QLabel(self._catalog_status)
        self.model_status.setStyleSheet("QLabel { color: palette(mid); }")
        self.model_status.setWordWrap(True)
        form.addWidget(QLabel("Reasoning"), 3, 0)
        form.addWidget(self.reasoning, 3, 1)
        form.addWidget(self.model_status, 3, 2, 1, 2)
        form.addWidget(self.dry_run, 4, 0, 1, 4)

        estimate = QGroupBox("Book estimate")
        estimate.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        estimate_form = QGridLayout(estimate)
        self.analysis_summary = QLabel("Analyzing EPUB...")
        self.analysis_summary.setStyleSheet("QLabel { font-size: 14px; }")
        self.analysis_tokens = QLabel("")
        self.analysis_tokens.setStyleSheet("QLabel { color: palette(mid); }")
        self.analysis_tokens.setWordWrap(True)
        self.input_price = QDoubleSpinBox()
        self.input_price.setRange(0, 10000)
        self.input_price.setDecimals(4)
        self.input_price.setSuffix(" $/M tokens")
        self.input_price.setValue(settings.input_price_per_million)
        self.output_price = QDoubleSpinBox()
        self.output_price.setRange(0, 10000)
        self.output_price.setDecimals(4)
        self.output_price.setSuffix(" $/M tokens")
        self.output_price.setValue(settings.output_price_per_million)
        estimate_form.addWidget(self.analysis_summary, 0, 0, 1, 4)
        estimate_form.addWidget(self.analysis_tokens, 1, 0, 1, 4)
        estimate_details = CollapsibleSection("Token distribution and pricing")
        estimate_content = QWidget()
        estimate_details.content_layout.addWidget(estimate_content)
        estimate_content_layout = QGridLayout(estimate_content)
        estimate_content_layout.setContentsMargins(0, 0, 0, 0)
        self.analysis_distribution = QLabel("")
        self.analysis_distribution.setWordWrap(True)
        estimate_content_layout.addWidget(QLabel("Tokens per unit"), 0, 0)
        estimate_content_layout.addWidget(self.analysis_distribution, 0, 1, 1, 3)
        estimate_content_layout.addWidget(QLabel("Input price"), 1, 0)
        estimate_content_layout.addWidget(self.input_price, 1, 1)
        estimate_content_layout.addWidget(QLabel("Output price"), 1, 2)
        estimate_content_layout.addWidget(self.output_price, 1, 3)
        self.estimate_details = estimate_details
        estimate_form.addWidget(estimate_details, 2, 0, 1, 4)
        self.route = QLabel()
        self.route.setWordWrap(True)
        self.route.setStyleSheet("QLabel { padding: 6px; }")
        self.input_format.currentTextChanged.connect(self._update_route)
        self.output_format.currentTextChanged.connect(self._update_route)
        self._update_route()

        advanced = CollapsibleSection("Advanced settings")
        advanced_content = QWidget()
        advanced.content_layout.addWidget(advanced_content)
        advanced_form = QGridLayout(advanced_content)
        advanced_form.setContentsMargins(0, 0, 0, 0)
        advanced_form.setHorizontalSpacing(14)
        advanced_form.setColumnStretch(1, 1)
        advanced_form.setColumnStretch(3, 1)
        self.chunking = QComboBox()
        self.chunking.addItems(["tokens", "chapters"])
        self.chunking.setCurrentText(settings.chunking_strategy)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 1000000)
        self.max_tokens.setValue(settings.max_tokens)
        self.concurrency = QSpinBox()
        self.concurrency.setRange(0, 1000)
        self.concurrency.setSpecialValueText("Auto (all requests)")
        self.concurrency.setValue(settings.max_concurrency)
        self.minimum_characters = QSpinBox()
        self.minimum_characters.setRange(0, 1000)
        self.minimum_characters.setSpecialValueText("Disabled")
        self.minimum_characters.setValue(settings.minimum_unit_characters)
        self.minimum_characters.setToolTip(
            "Units shorter than this are left unchanged. This avoids translating "
            "isolated page markers such as I or V. Use 0 to translate everything."
        )
        self.retries = QSpinBox()
        self.retries.setRange(1, 20)
        self.retries.setValue(settings.retries)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 3600)
        self.timeout.setValue(settings.timeout_seconds)
        advanced_form.addWidget(QLabel("Chunking"), 0, 0)
        advanced_form.addWidget(self.chunking, 0, 1)
        advanced_form.addWidget(QLabel("Maximum token estimate"), 0, 2)
        advanced_form.addWidget(self.max_tokens, 0, 3)
        advanced_form.addWidget(QLabel("Retries"), 1, 0)
        advanced_form.addWidget(self.retries, 1, 1)
        advanced_form.addWidget(QLabel("Timeout (seconds)"), 1, 2)
        advanced_form.addWidget(self.timeout, 1, 3)
        advanced_form.addWidget(QLabel("Parallel requests"), 2, 0)
        advanced_form.addWidget(self.concurrency, 2, 1)
        advanced_form.addWidget(QLabel("Minimum unit characters"), 2, 2)
        advanced_form.addWidget(self.minimum_characters, 2, 3)
        advanced_form.addWidget(QLabel("Layout"), 3, 0)
        advanced_form.addWidget(self.layout_choice, 3, 1)
        advanced_form.addWidget(QLabel("Sentences per unit"), 3, 2)
        advanced_form.addWidget(self.sentences, 3, 3)
        advanced_form.addWidget(QLabel("Translation style"), 4, 0)
        advanced_form.addWidget(self.style, 4, 1)
        advanced_form.addWidget(self.notes, 4, 2, 1, 2)
        self.advanced_section = advanced
        self.save_defaults = QCheckBox("Save these values as defaults")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("The original book is never modified."))
        layout.addWidget(self.route)
        layout.addLayout(form)
        layout.addWidget(estimate)
        layout.addWidget(advanced)
        layout.addWidget(self.save_defaults)
        layout.addWidget(buttons)
        self.model.currentTextChanged.connect(self._model_changed)
        self.input_price.valueChanged.connect(self._update_analysis_label)
        self.output_price.valueChanged.connect(self._update_analysis_label)
        self.sample.valueChanged.connect(self._analyze_book)
        self.max_tokens.valueChanged.connect(self._analyze_book)
        self.concurrency.valueChanged.connect(self._update_analysis_label)
        self.minimum_characters.valueChanged.connect(self._analyze_book)
        self.sentences.valueChanged.connect(self._analyze_book)
        self.layout_choice.currentTextChanged.connect(self._analyze_book)
        self.chunking.currentTextChanged.connect(self._analyze_book)
        self.input_format.currentTextChanged.connect(self._analyze_book)
        self._model_changed(self.model.currentText())
        self._analyze_book()

    def values(self, original: PluginSettings) -> PluginSettings:
        provider_models = dict(original.provider_models)
        provider_models[original.provider_preset] = self.model.currentText().strip()
        provider_prices = dict(original.provider_prices)
        provider_prices[original.provider_preset] = {
            "input": self.input_price.value(),
            "output": self.output_price.value(),
        }
        return PluginSettings(
            **{
                **original.__dict__,
                "source_language": self.source.text().strip(),
                "target_language": self.target.text().strip(),
                "model": self.model.currentText().strip(),
                "reasoning_effort": self.reasoning.currentData() or "provider-default",
                "output_format": self.output_format.currentText(),
                "layout": self.layout_choice.currentText(),
                "sentences_per_unit": self.sentences.value(),
                "translation_style": self.style.currentText(),
                "translator_notes": self.notes.isChecked(),
                "chunking_strategy": self.chunking.currentText(),
                "max_tokens": self.max_tokens.value(),
                "max_concurrency": self.concurrency.value(),
                "minimum_unit_characters": self.minimum_characters.value(),
                "input_price_per_million": self.input_price.value(),
                "output_price_per_million": self.output_price.value(),
                "provider_models": provider_models,
                "provider_prices": provider_prices,
                "retries": self.retries.value(),
                "timeout_seconds": self.timeout.value(),
            }
        )

    def _accept_if_valid(self):
        from calibre_plugins.epub_dual_language.controller import (
            options_from_settings,
            provider_from_settings,
        )
        from qt.core import QMessageBox

        try:
            settings = self.values(self._original_settings)
            provider = provider_from_settings(settings, None)
            try:
                from epub_dual_language.models import is_openrouter_batch_model
            except ImportError:
                from ..core.models import is_openrouter_batch_model
            if is_openrouter_batch_model(provider):
                raise ValueError(
                    "OpenRouter :batch models are asynchronous and are not supported "
                    "by this translator. Select the same model without the ':batch' suffix."
                )
            options_from_settings(settings, dry_run=self.is_dry_run())
        except (TypeError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid run settings", str(exc))
            return
        self.accept()

    def limit_units(self):
        return self.sample.value() or None

    def is_dry_run(self):
        return self.dry_run.isChecked()

    def selected_input_format(self):
        return self.input_format.currentText()

    def _update_route(self):
        source = self.input_format.currentText() or "?"
        output = self.output_format.currentText() or "?"
        stages = [source]
        if source != "EPUB":
            stages.append("temporary EPUB")
        stages.append("bilingual EPUB")
        if output != "EPUB":
            stages.append(output)
        self.route.setText(
            "<b>Conversion path:</b> "
            + " → ".join(stages)
            + ("<br>Calibre conversion may change layout or metadata." if source != "EPUB" or output != "EPUB" else "")
        )

    def _model_changed(self, model_id):
        selected = model_id.strip()
        entry = self._model_catalog.get(selected)
        if entry is not None:
            self.input_price.setValue(entry.input_price_per_million)
            self.output_price.setValue(entry.output_price_per_million)
            self.model.setToolTip(entry.name)
        self._update_reasoning_choices(selected, entry)
        if (
            self._original_settings.provider_preset == "openrouter"
            and selected.lower().endswith(":batch")
        ):
            self.model_status.setText(
                "⚠ OpenRouter :batch models use a separate asynchronous API and "
                "cannot be used here. Select the same model without ':batch'."
            )
            self.model_status.setStyleSheet(
                "QLabel { color: #e0a000; font-weight: 600; }"
            )
        else:
            status = self._catalog_status
            if entry is not None and entry.minimum_reasoning_effort:
                status += (
                    f" Lowest ({entry.minimum_reasoning_effort}) is recommended "
                    "for book translation."
                )
            self.model_status.setText(status)
            self.model_status.setStyleSheet("QLabel { color: palette(mid); }")
        self._update_analysis_label()

    def _update_reasoning_choices(self, selected, entry):
        self.reasoning.blockSignals(True)
        self.reasoning.clear()
        self.reasoning.addItem("Provider default", "provider-default")
        efforts = entry.reasoning_efforts if entry is not None else ()
        for effort in efforts:
            self.reasoning.addItem(effort.capitalize(), effort)
        preferred = entry.minimum_reasoning_effort if entry is not None else ""
        if selected == self._original_settings.model:
            preferred = self._original_settings.reasoning_effort or preferred
        if not preferred:
            preferred = "provider-default"
        if preferred and self.reasoning.findData(preferred) < 0:
            self.reasoning.addItem(preferred.capitalize(), preferred)
        index = self.reasoning.findData(preferred)
        self.reasoning.setCurrentIndex(max(0, index))
        self.reasoning.blockSignals(False)

    def _analyze_book(self, *_args):
        source = self._input_paths.get(self.input_format.currentText())
        if source is None or self.input_format.currentText() != "EPUB":
            self._analysis = None
            self.analysis_summary.setText("Estimate unavailable for this input format")
            self.analysis_tokens.setText(
                "EPUB analysis will run after Calibre converts the source."
            )
            self.analysis_distribution.setText("Not available")
            return
        try:
            try:
                from epub_dual_language.analysis import analyze_epub
            except ImportError:
                from ..core.analysis import analyze_epub
            self._analysis = analyze_epub(
                source,
                layout=self.layout_choice.currentText(),
                sentences_per_unit=self.sentences.value(),
                chunking_strategy=self.chunking.currentText(),
                max_tokens=self.max_tokens.value(),
                limit_units=self.limit_units(),
                minimum_unit_characters=self.minimum_characters.value(),
            )
        except Exception as exc:
            self._analysis = None
            self.analysis_summary.setText("Book estimate unavailable")
            self.analysis_tokens.setText(f"The EPUB could not be analyzed: {exc}")
            self.analysis_distribution.setText("Not available")
            return
        self._update_analysis_label()

    def _update_analysis_label(self, *_args):
        item = self._analysis
        if item is None:
            return
        cost = item.estimated_cost(self.input_price.value(), self.output_price.value())
        concurrency = self.concurrency.value() or max(1, item.request_count)
        waves = (item.request_count + concurrency - 1) // concurrency
        self.analysis_summary.setText(
            f"<b>{item.unit_count:,} units</b>  ·  {item.request_count:,} requests  ·  "
            f"{waves:,} parallel waves  ·  <b>~${cost:.4f}</b> incl. buffer"
        )
        self.analysis_tokens.setText(
            f"Estimated {item.estimated_input_tokens:,} input + "
            f"{item.estimated_output_tokens:,} output tokens. Actual time and cost "
            "depend on model output, reasoning, retries, and provider load. "
            "Cost includes a 70% contingency based on completed-book results."
        )
        self.analysis_distribution.setText(
            f"{item.minimum_tokens:,} min  ·  {item.median_tokens:,} median  ·  "
            f"{item.p90_tokens:,} p90  ·  {item.maximum_tokens:,} max"
        )

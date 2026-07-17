from __future__ import annotations

from qt.core import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
)

from calibre_plugins.epub_dual_language.config import PluginSettings


class RunDialog(QDialog):
    def __init__(self, settings: PluginSettings, parent=None):
        super().__init__(parent)
        self._original_settings = settings
        self.setWindowTitle("Create dual-language EPUB")
        form = QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.source = QLineEdit(settings.source_language)
        self.target = QLineEdit(settings.target_language)
        self.provider = QComboBox()
        self.provider.addItems(["OpenRouter", "OpenAI", "Custom"])
        self.provider.setCurrentIndex({"openrouter": 0, "openai": 1, "custom": 2}.get(settings.provider_preset, 0))
        self.model = QLineEdit(settings.model)
        self.fallback = QLineEdit(settings.fallback_model)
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
        pair(1, "Provider", self.provider, "Model", self.model)
        form.addWidget(QLabel("Fallback model"), 2, 0)
        form.addWidget(self.fallback, 2, 1, 1, 3)
        pair(3, "Layout", self.layout_choice, "Sentences per unit", self.sentences)
        pair(4, "Translation style", self.style, "Optional sample limit", self.sample)
        form.addWidget(self.notes, 5, 0, 1, 2)
        form.addWidget(self.dry_run, 5, 2, 1, 2)

        advanced = QGroupBox("Advanced")
        advanced.setCheckable(True)
        advanced.setChecked(False)
        advanced_form = QGridLayout(advanced)
        advanced_form.setHorizontalSpacing(14)
        advanced_form.setColumnStretch(1, 1)
        advanced_form.setColumnStretch(3, 1)
        self.chunking = QComboBox()
        self.chunking.addItems(["tokens", "chapters"])
        self.chunking.setCurrentText(settings.chunking_strategy)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 1000000)
        self.max_tokens.setValue(settings.max_tokens)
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
        self.save_defaults = QCheckBox("Save these values as defaults")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("The original EPUB is never modified. One selected EPUB is supported."))
        layout.addLayout(form)
        layout.addWidget(advanced)
        layout.addWidget(self.save_defaults)
        layout.addWidget(buttons)

    def values(self, original: PluginSettings) -> PluginSettings:
        return PluginSettings(
            **{
                **original.__dict__,
                "source_language": self.source.text().strip(),
                "target_language": self.target.text().strip(),
                "provider_preset": ["openrouter", "openai", "custom"][self.provider.currentIndex()],
                "model": self.model.text().strip(),
                "fallback_model": self.fallback.text().strip(),
                "layout": self.layout_choice.currentText(),
                "sentences_per_unit": self.sentences.value(),
                "translation_style": self.style.currentText(),
                "translator_notes": self.notes.isChecked(),
                "chunking_strategy": self.chunking.currentText(),
                "max_tokens": self.max_tokens.value(),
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
            provider_from_settings(settings, None)
            options_from_settings(settings, dry_run=self.is_dry_run())
        except (TypeError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid run settings", str(exc))
            return
        self.accept()

    def limit_units(self):
        return self.sample.value() or None

    def is_dry_run(self):
        return self.dry_run.isChecked()

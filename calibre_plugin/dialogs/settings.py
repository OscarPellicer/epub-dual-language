from __future__ import annotations

from calibre.utils.config import JSONConfig
from qt.core import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QThread,
    QTabWidget,
    QObject,
    QVBoxLayout,
    QWidget,
    pyqtSignal,
)

from calibre_plugins.epub_dual_language.config import (
    PluginSettings,
    load_settings,
    save_settings,
)
from calibre_plugins.epub_dual_language.controller import (
    credential_source_for_settings,
    options_from_settings,
    provider_preset_defaults,
    provider_from_settings,
    saved_key_for_settings,
)


PREFS = JSONConfig("plugins/epub_dual_language")


class _ConnectionWorker(QObject):
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, settings):
        super().__init__()
        self.settings = settings

    def run(self):
        key = None
        try:
            try:
                from epub_dual_language.models import resolve_api_key
                from epub_dual_language.openrouter import client_for_provider
            except ImportError:
                from ..core.models import resolve_api_key
                from ..core.openrouter import client_for_provider

            base_provider = provider_from_settings(self.settings, None)
            key, source = resolve_api_key(
                base_provider,
                saved_key=saved_key_for_settings(self.settings),
            )
            if base_provider.requires_api_key and not key:
                raise ValueError(
                    f"{base_provider.display_name} credentials are not configured."
                )
            client_for_provider(provider_from_settings(self.settings, key)).test_connection()
        except Exception as exc:
            try:
                from epub_dual_language.diagnostics import sanitize_diagnostics
            except ImportError:
                from ..core.diagnostics import sanitize_diagnostics
            self.failed.emit(sanitize_diagnostics(str(exc), [key or ""]))
        else:
            self.succeeded.emit(f"Connection test succeeded ({source}; value hidden).")


class SettingsWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = load_settings(PREFS)
        self._saved_keys = dict(self.settings.saved_keys)
        self._provider_models = dict(self.settings.provider_models)
        self._provider_fallback_models = dict(self.settings.provider_fallback_models)
        self._provider_prices = dict(self.settings.provider_prices)
        self._provider_models.setdefault(self.settings.provider_preset, self.settings.model)
        self._provider_fallback_models.setdefault(
            self.settings.provider_preset, self.settings.fallback_model
        )
        self._provider_prices.setdefault(
            self.settings.provider_preset,
            {
                "input": self.settings.input_price_per_million,
                "output": self.settings.output_price_per_million,
            },
        )
        if self.settings.api_key and self.settings.api_key_provider not in self._saved_keys:
            self._saved_keys[self.settings.api_key_provider] = self.settings.api_key
        self._provider_profiles = {
            "custom": (
                (self.settings.provider_name, self.settings.base_url)
                if self.settings.provider_preset == "custom"
                else ("Custom service", "http://localhost:8000/v1")
            ),
        }
        for preset in ("openrouter", "openai", "anthropic", "ollama"):
            self._provider_profiles[preset] = provider_preset_defaults(preset)
        self.source = QLineEdit(self.settings.source_language)
        self.target = QLineEdit(self.settings.target_language)
        self.provider = QComboBox()
        self.provider.addItem("OpenRouter", "openrouter")
        self.provider.addItem("OpenAI", "openai")
        self.provider.addItem("Anthropic (Claude)", "anthropic")
        self.provider.addItem("Ollama (local)", "ollama")
        self.provider.addItem("Custom OpenAI-compatible service", "custom")
        self.provider.setCurrentIndex(max(0, self.provider.findData(self.settings.provider_preset)))
        self.provider_name = QLineEdit(self.settings.provider_name)
        self.base_url = QLineEdit(self.settings.base_url)
        self.api_key = QLineEdit(self._saved_keys.get(self.settings.provider_preset, ""))
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.model = QLineEdit(self.settings.model)
        self.fallback = QLineEdit(self.settings.fallback_model)
        self.layout_choice = QComboBox()
        self.layout_choice.addItems(["paragraph", "sentence"])
        self.layout_choice.setCurrentText(self.settings.layout)
        self.sentences = QSpinBox()
        self.sentences.setRange(1, 100)
        self.sentences.setValue(self.settings.sentences_per_unit)
        self.style = QComboBox()
        self.style.addItems(["italic", "muted", "italic-muted", "plain"])
        self.style.setCurrentText(self.settings.translation_style)
        self.notes = QCheckBox("Allow sparse translator notes")
        self.notes.setChecked(self.settings.translator_notes)
        self.headers = QPlainTextEdit(self.settings.extra_headers)
        self.headers.setMaximumHeight(72)
        self.headers.setToolTip("One Header: value per line; never put API keys in headers here.")
        self.chunking = QComboBox()
        self.chunking.addItems(["tokens", "chapters"])
        self.chunking.setCurrentText(self.settings.chunking_strategy)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 1000000)
        self.max_tokens.setValue(self.settings.max_tokens)
        self.concurrency = QSpinBox()
        self.concurrency.setRange(0, 1000)
        self.concurrency.setSpecialValueText("Auto (all requests)")
        self.concurrency.setValue(self.settings.max_concurrency)
        self.minimum_characters = QSpinBox()
        self.minimum_characters.setRange(0, 1000)
        self.minimum_characters.setSpecialValueText("Disabled")
        self.minimum_characters.setValue(self.settings.minimum_unit_characters)
        self.minimum_characters.setToolTip(
            "Leave shorter units unchanged; 5 avoids isolated Roman numeral markers."
        )
        self.retries = QSpinBox()
        self.retries.setRange(1, 20)
        self.retries.setValue(self.settings.retries)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 3600)
        self.timeout.setValue(self.settings.timeout_seconds)
        self.output_mode = QComboBox()
        self.output_mode.addItem("Add as a new Calibre book (recommended)", "library")
        self.output_mode.addItem("Save to a chosen directory", "directory")
        self.output_mode.setCurrentIndex(max(0, self.output_mode.findData(self.settings.output_mode)))
        self.output_directory = QLineEdit(self.settings.output_directory)
        choose_output = QPushButton("Choose…")
        choose_output.clicked.connect(self._choose_output_directory)
        output_row = QWidget()
        output_layout = QHBoxLayout(output_row)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_layout.addWidget(self.output_directory)
        output_layout.addWidget(choose_output)
        self.output_naming = QComboBox()
        self.output_naming.addItem("Add .<language>.dual suffix", "suffix")
        self.output_naming.addItem("Use translated title suffix", "title")
        self.output_naming.setCurrentIndex(max(0, self.output_naming.findData(self.settings.output_naming)))
        self.output_format = QComboBox()
        for fmt in ("EPUB", "AZW3", "MOBI", "PDF", "DOCX", "FB2", "HTMLZ", "TXT"):
            self.output_format.addItem(fmt)
        self.output_format.setCurrentText(self.settings.output_format.upper())
        self.retention = QComboBox()
        self.retention.addItems(["Keep last-run diagnostics", "Keep no diagnostics"])
        self.retention.setCurrentIndex(0 if self.settings.diagnostic_retention == "last-run" else 1)
        self.credential_status = QLabel()
        self.test_button = QPushButton("Test connection")
        self.test_button.clicked.connect(self.test_connection)
        self.provider.currentIndexChanged.connect(self._provider_changed)

        def group(title):
            box = QGroupBox(title)
            grid = QGridLayout(box)
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(8)
            grid.setColumnStretch(1, 1)
            grid.setColumnStretch(3, 1)
            return box, grid

        def pair(grid, row, left_label, left_widget, right_label, right_widget):
            grid.addWidget(QLabel(left_label), row, 0)
            grid.addWidget(left_widget, row, 1)
            grid.addWidget(QLabel(right_label), row, 2)
            grid.addWidget(right_widget, row, 3)

        translation_box, translation = group("Translation")
        pair(translation, 0, "Source language (blank = Auto)", self.source, "Target language", self.target)
        pair(translation, 1, "Layout", self.layout_choice, "Sentences per unit", self.sentences)
        pair(translation, 2, "Translation style", self.style, "", self.notes)

        provider_box, provider_grid = group("Provider")
        pair(provider_grid, 0, "Provider preset", self.provider, "Model", self.model)
        pair(provider_grid, 1, "Provider name", self.provider_name, "Base URL", self.base_url)
        provider_grid.addWidget(QLabel("Provider API key"), 2, 0)
        provider_grid.addWidget(self.api_key, 2, 1, 1, 3)
        provider_grid.addWidget(QLabel("Fallback model"), 3, 0)
        provider_grid.addWidget(self.fallback, 3, 1, 1, 3)
        provider_grid.addWidget(QLabel("Extra headers"), 4, 0, 1, 1)
        provider_grid.addWidget(self.headers, 4, 1, 1, 3)

        output_box, output_grid = group("Output")
        pair(output_grid, 0, "Output", self.output_mode, "Output format", self.output_format)
        output_grid.addWidget(QLabel("Output naming"), 1, 0)
        output_grid.addWidget(self.output_naming, 1, 1)
        output_grid.addWidget(QLabel("Output directory"), 2, 0)
        output_grid.addWidget(output_row, 2, 1, 1, 3)

        advanced_box, advanced_grid = group("Advanced")
        pair(advanced_grid, 0, "Chunking strategy", self.chunking, "Maximum token estimate", self.max_tokens)
        pair(advanced_grid, 1, "Retries", self.retries, "Timeout (seconds)", self.timeout)
        pair(advanced_grid, 2, "Parallel requests", self.concurrency, "Diagnostic retention", self.retention)
        advanced_grid.addWidget(QLabel("Minimum unit characters"), 3, 0)
        advanced_grid.addWidget(self.minimum_characters, 3, 1)

        help_label = QLabel(
            "Credentials come from the selected service: an OpenRouter key is for "
            "OpenRouter, an OpenAI key is for OpenAI, an Anthropic key is for Anthropic, and custom endpoints require "
            "credentials from that service. Local Ollama does not require a key. "
            "Keys are not assumed interchangeable. "
            "Environment variables override this saved key. A saved key is plain text "
            "in Calibre's local plugin configuration."
        )
        help_label.setWordWrap(True)
        help_label.setMinimumWidth(640)
        help_label.setMaximumWidth(900)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)
        tabs = QTabWidget()
        translation_page = QWidget()
        translation_layout = QVBoxLayout(translation_page)
        translation_layout.addWidget(translation_box)
        translation_layout.addWidget(output_box)
        translation_layout.addStretch(1)
        provider_page = QWidget()
        provider_layout = QVBoxLayout(provider_page)
        provider_layout.addWidget(provider_box)
        provider_layout.addStretch(1)
        advanced_page = QWidget()
        advanced_layout = QVBoxLayout(advanced_page)
        advanced_layout.addWidget(advanced_box)
        advanced_layout.addStretch(1)
        tabs.addTab(translation_page, "Translation & output")
        tabs.addTab(provider_page, "Provider")
        tabs.addTab(advanced_page, "Advanced")
        layout.addWidget(tabs)
        layout.addWidget(self.credential_status)
        layout.addWidget(help_label)
        layout.addWidget(self.test_button)
        self.setMinimumWidth(720)
        self._active_provider = self.provider.currentData()
        self._apply_provider_profile(self._active_provider)
        self._update_credential_status()

    def _provider_changed(self):
        self._saved_keys[self._active_provider] = self.api_key.text()
        self._provider_models[self._active_provider] = self.model.text().strip()
        self._provider_fallback_models[self._active_provider] = self.fallback.text().strip()
        self._provider_profiles[self._active_provider] = (
            self.provider_name.text(),
            self.base_url.text(),
        )
        self._active_provider = self.provider.currentData()
        self.api_key.setText(self._saved_keys.get(self._active_provider, ""))
        default_models = {
            "openrouter": "google/gemini-3.7-flash",
            "openai": "gpt-5-mini",
            "anthropic": "claude-sonnet-5-6",
            "ollama": "qwen3:8b",
            "custom": "",
        }
        self.model.setText(
            self._provider_models.get(
                self._active_provider, default_models[self._active_provider]
            )
        )
        self.fallback.setText(
            self._provider_fallback_models.get(self._active_provider, "")
        )
        self._apply_provider_profile(self._active_provider)
        self._update_credential_status()

    def _apply_provider_profile(self, preset):
        defaults = self._provider_profiles.get(preset)
        if defaults is None:
            defaults = (self.provider_name.text(), self.base_url.text())
        self.provider_name.setText(defaults[0])
        self.base_url.setText(defaults[1])
        is_custom = preset == "custom"
        self.provider_name.setReadOnly(not is_custom)
        self.base_url.setReadOnly(not is_custom)

    def _update_credential_status(self):
        if self.provider.currentData() == "ollama":
            self.credential_status.setText(
                "Active credential: not required for local Ollama"
            )
            return
        try:
            current_settings = self.values()
            source = credential_source_for_settings(current_settings)
            provider = provider_from_settings(current_settings, None)
        except (TypeError, ValueError):
            self.credential_status.setText(
                "Provider configuration incomplete: enter a valid model and endpoint."
            )
            return
        if source.startswith("environment:"):
            self.credential_status.setText(f"Active credential: {source} (value hidden)")
        elif source == "saved plugin configuration":
            self.credential_status.setText("Active credential: saved plugin key (plaintext storage)")
        elif not provider.requires_api_key:
            self.credential_status.setText(
                "Active credential: none (provider permits unauthenticated access)"
            )
        else:
            self.credential_status.setText("Active credential: not configured")

    def values(self) -> PluginSettings:
        current_provider = self.provider.currentData()
        saved_keys = dict(self._saved_keys)
        saved_keys[current_provider] = self.api_key.text()
        provider_models = dict(self._provider_models)
        provider_models[current_provider] = self.model.text().strip()
        provider_fallback_models = dict(self._provider_fallback_models)
        provider_fallback_models[current_provider] = self.fallback.text().strip()
        default_prices = {
            "openrouter": {"input": 0.5, "output": 3.0},
            "openai": {"input": 0.25, "output": 2.0},
            "anthropic": {"input": 2.0, "output": 10.0},
            "ollama": {"input": 0.0, "output": 0.0},
            "custom": {"input": 0.0, "output": 0.0},
        }
        prices = self._provider_prices.get(current_provider, default_prices[current_provider])
        return PluginSettings(
            source_language=self.source.text().strip(),
            target_language=self.target.text().strip(),
            provider_preset=self.provider.currentData(),
            provider_name=self.provider_name.text().strip(),
            base_url=self.base_url.text().strip(),
            api_key=self.api_key.text(),
            api_key_provider=current_provider,
            saved_keys=saved_keys,
            provider_models=provider_models,
            provider_fallback_models=provider_fallback_models,
            provider_prices=dict(self._provider_prices),
            extra_headers=self.headers.toPlainText(),
            chunking_strategy=self.chunking.currentText(),
            max_tokens=self.max_tokens.value(),
            max_concurrency=self.concurrency.value(),
            minimum_unit_characters=self.minimum_characters.value(),
            input_price_per_million=float(prices.get("input", 0)),
            output_price_per_million=float(prices.get("output", 0)),
            model=self.model.text().strip(),
            fallback_model=self.fallback.text().strip(),
            layout=self.layout_choice.currentText(),
            sentences_per_unit=self.sentences.value(),
            translation_style=self.style.currentText(),
            translator_notes=self.notes.isChecked(),
            retries=self.retries.value(),
            timeout_seconds=self.timeout.value(),
            output_mode=self.output_mode.currentData(),
            output_directory=self.output_directory.text().strip(),
            output_naming=self.output_naming.currentData(),
            output_format=self.output_format.currentText(),
            diagnostic_retention="last-run" if self.retention.currentIndex() == 0 else "none",
        )

    def save_settings(self):
        save_settings(PREFS, self.values())

    def validate(self):
        try:
            settings = self.values()
            provider_from_settings(settings, None)
            options_from_settings(settings)
        except (TypeError, ValueError) as exc:
            from qt.core import QMessageBox

            QMessageBox.warning(self, "Invalid settings", str(exc))
            return False
        return True

    def _choose_output_directory(self):
        chosen = QFileDialog.getExistingDirectory(self, "Choose output directory", self.output_directory.text())
        if chosen:
            self.output_directory.setText(chosen)

    def test_connection(self):
        if not self.validate():
            return
        self.test_button.setEnabled(False)
        self._connection_thread = QThread(self)
        self._connection_worker = _ConnectionWorker(self.values())
        self._connection_worker.moveToThread(self._connection_thread)
        self._connection_thread.started.connect(self._connection_worker.run)
        self._connection_worker.succeeded.connect(self._connection_succeeded)
        self._connection_worker.failed.connect(self._connection_failed)
        self._connection_worker.succeeded.connect(self._connection_thread.quit)
        self._connection_worker.failed.connect(self._connection_thread.quit)
        self._connection_thread.finished.connect(self._connection_worker.deleteLater)
        self._connection_thread.finished.connect(self._connection_thread.deleteLater)
        self._connection_thread.start()

    def _connection_succeeded(self, message):
        from qt.core import QMessageBox

        self.test_button.setEnabled(True)
        QMessageBox.information(self, "Connection test", message)

    def _connection_failed(self, message):
        from qt.core import QMessageBox
        try:
            from epub_dual_language.diagnostics import sanitize_diagnostics
        except ImportError:
            from ..core.diagnostics import sanitize_diagnostics

        self.test_button.setEnabled(True)
        QMessageBox.warning(self, "Connection test failed", sanitize_diagnostics(message, [self.api_key.text()]))

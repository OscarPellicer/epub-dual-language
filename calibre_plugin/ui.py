"""Qt/Calibre adapter for the shared EPUB translation service."""

from __future__ import annotations

from pathlib import Path
import copy
import tempfile
import time

from calibre.gui2.actions import InterfaceAction
from qt.core import (
    QDialog,
    QMessageBox,
    QObject,
    QProgressDialog,
    QThread,
    QUrl,
    pyqtSignal,
)

from calibre_plugins.epub_dual_language.config import load_settings, save_settings
from calibre_plugins.epub_dual_language.controller import (
    next_dual_title,
    next_versioned_path,
    saved_key_for_settings,
    options_from_settings,
    provider_from_settings,
    selected_book,
)
from calibre_plugins.epub_dual_language.dialogs.run import RunDialog
from calibre_plugins.epub_dual_language.dialogs.settings import PREFS
try:
    from epub_dual_language.diagnostics import sanitize_diagnostics
    from epub_dual_language.models import CancellationToken, TranslationProgress
    from epub_dual_language.service import TranslationService
    from epub_dual_language.epub_validation import output_path_for
    from epub_dual_language.diagnostics import Diagnostic
except ImportError:  # The build nests the shared core under this plugin namespace.
    from .core.diagnostics import sanitize_diagnostics
    from .core.models import CancellationToken, TranslationProgress
    from .core.service import TranslationService
    from .core.epub_validation import output_path_for
    from .core.diagnostics import Diagnostic


BUG_URL = "https://github.com/OscarPellicer/epub-dual-language/issues/new?template=bug_report.yml"


class TranslationWorker(QObject):
    progress = pyqtSignal(object)
    finished = pyqtSignal(object)
    failed = pyqtSignal(object)

    def __init__(self, input_path, output_path, options, provider, cancellation, overwrite=False):
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path
        self.options = options
        self.provider = provider
        self.cancellation = cancellation
        self.overwrite = overwrite
        self._last_progress = TranslationProgress("starting", 0, 0)

    def run(self):
        try:
            result = TranslationService().translate(
                self.input_path,
                self.output_path,
                options=self.options,
                provider=self.provider,
                progress_callback=self._report_progress,
                cancellation=self.cancellation,
                overwrite=self.overwrite,
            )
        except Exception as exc:  # A structured UI error is emitted on the main thread.
            self.failed.emit(
                Diagnostic(
                    summary="Translation failed.",
                    stage=self._last_progress.stage,
                    last_completed=self._last_progress.completed,
                    detail=sanitize_diagnostics(str(exc), [self.provider.api_key or ""]),
                )
            )
        else:
            self.finished.emit(result)

    def _report_progress(self, progress):
        self._last_progress = progress
        self.progress.emit(progress)


class EpubDualLanguageAction(InterfaceAction):
    name = "EPUB Dual Language"
    action_spec = (
        "Dual Language",
        "images/icon.png",
        "Translate one selected EPUB into a separate bilingual EPUB",
        None,
    )
    action_type = "current"
    action_add_menu = True

    def genesis(self):
        self._closing = False
        self._finishing = False
        self._ensure_default_context_menu()
        self._load_plugin_icon()
        self.qaction.triggered.connect(self.show_run_dialog)
        self.qaction.setToolTip("Create a separate bilingual EPUB")
        from qt.core import QMenu

        menu = QMenu(self.gui)
        translate_action = menu.addAction("Translate selected EPUB")
        translate_action.triggered.connect(self.show_run_dialog)
        menu.addSeparator()
        settings_action = menu.addAction("Settings")
        settings_action.triggered.connect(self.show_settings)
        self.qaction.setMenu(menu)

    def _ensure_default_context_menu(self):
        """Place this book action in Calibre's context menu once on install.

        Calibre stores toolbar and context-menu placement independently.  Add
        the action only on first initialization so a user who later removes it
        is not continuously overridden.
        """
        try:
            from calibre.gui2 import gprefs

            marker = "epub_dual_language_context_menu_initialized"
            if gprefs.get(marker, False):
                return
            current = list(gprefs.get("action-layout-context-menu", ()))
            if self.name not in current:
                current.append(self.name)
                gprefs["action-layout-context-menu"] = tuple(current)
            gprefs[marker] = True
        except Exception:
            # Menu placement must never prevent the action from loading.
            return

    def _load_plugin_icon(self):
        """Load the user-plugin resource explicitly for toolbar/menu copies."""
        try:
            from qt.core import QIcon, QPixmap

            data = self.load_resources(["images/icon.png"]).get("images/icon.png")
            if not data:
                return
            pixmap = QPixmap()
            if not pixmap.loadFromData(data):
                return
            icon = QIcon(pixmap)
            self.qaction.setIcon(icon)
            if hasattr(self, "menuless_qaction"):
                self.menuless_qaction.setIcon(icon)
        except Exception:
            # An icon failure must not disable translation.
            return

    def apply_settings(self):
        return None

    def show_run_dialog(self):
        if getattr(self, "_translation_active", False):
            QMessageBox.information(self.gui, "Translation in progress", "Finish or cancel the active translation first.")
            return
        selected_ids = list(self.gui.library_view.get_selected_ids())
        available_inputs = self._selected_book_formats(selected_ids)
        source, error = selected_book(
            [next(iter(available_inputs.values()))] if available_inputs else []
        )
        if error:
            QMessageBox.warning(self.gui, "EPUB Dual Language", error)
            return
        settings = load_settings(PREFS)
        model_catalog = []
        catalog_status = (
            "Model catalog lookup is disabled for this provider; enter its model ID manually."
        )
        if settings.provider_preset == "openrouter":
            try:
                from epub_dual_language.model_catalog import fetch_openrouter_models
            except ImportError:
                from .core.model_catalog import fetch_openrouter_models
            try:
                model_catalog = fetch_openrouter_models(timeout_seconds=3)
                catalog_status = (
                    f"OpenRouter catalog loaded ({len(model_catalog):,} models); "
                    "type to filter."
                )
            except Exception as exc:
                # The model field remains editable when the optional catalog is
                # offline or slow, so catalog access never blocks translation.
                model_catalog = []
                catalog_status = (
                    "OpenRouter catalog unavailable; enter a model ID manually. "
                    f"Translation is unaffected. ({type(exc).__name__})"
                )
        elif settings.provider_preset == "anthropic":
            try:
                from epub_dual_language.model_catalog import ANTHROPIC_MODELS
            except ImportError:
                from .core.model_catalog import ANTHROPIC_MODELS
            model_catalog = list(ANTHROPIC_MODELS)
            catalog_status = "Claude models with list prices; other model IDs can be typed in."
        dialog = RunDialog(
            settings,
            tuple(available_inputs),
            self._available_output_formats(),
            self.gui,
            input_paths=available_inputs,
            model_catalog=model_catalog,
            catalog_status=catalog_status,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        run_settings = dialog.values(settings)
        source = available_inputs[dialog.selected_input_format()]
        if dialog.save_defaults.isChecked():
            save_settings(PREFS, run_settings)
        self._start_translation(
            source,
            run_settings,
            dialog.limit_units(),
            dialog.is_dry_run(),
            selected_ids[0],
        )

    def show_settings(self):
        self.interface_action_base_plugin.do_user_config(parent=self.gui)

    def _selected_book_formats(self, ids=None):
        ids = list(self.gui.library_view.get_selected_ids()) if ids is None else list(ids)
        if len(ids) != 1:
            return {}
        # library_view returns Calibre book ids.  The legacy facade's formats()
        # method expects a row index; use the modern cache, whose API is id-based.
        db = getattr(self.gui.current_db, "new_api", self.gui.current_db)
        book_id = ids[0]
        formats = {str(fmt).upper() for fmt in (db.formats(book_id) or [])}
        priority = ("EPUB", "AZW3", "MOBI", "DOCX", "FB2", "HTMLZ", "PDF", "TXT")
        ordered = sorted(formats, key=lambda item: (priority.index(item) if item in priority else len(priority), item))
        result = {}
        for fmt in ordered:
            path = db.format(book_id, fmt, as_path=True)
            if path:
                result[fmt] = Path(path)
        return result

    def _selected_epub_paths(self, ids=None):
        """Compatibility helper retained for tests and older plugin calls."""
        formats = self._selected_book_formats(ids)
        return list(formats.values())[:1]

    @staticmethod
    def _available_output_formats():
        try:
            from calibre.customize.ui import available_output_formats

            values = tuple(sorted(str(value).upper() for value in available_output_formats()))
            if values:
                return values
        except Exception:
            pass
        return ("EPUB", "AZW3", "MOBI", "PDF", "DOCX", "FB2", "HTMLZ", "TXT")

    def _start_translation(
        self,
        source,
        settings,
        limit_units,
        dry_run=False,
        source_book_id=None,
        source_metadata=None,
    ):
        if getattr(self, "_translation_active", False):
            return
        if source_metadata is None:
            if source_book_id is None:
                raise ValueError("The source Calibre book ID is required.")
            db = getattr(self.gui.current_db, "new_api", self.gui.current_db)
            metadata = db.get_metadata(source_book_id)
            deepcopy = getattr(metadata, "deepcopy", None)
            source_metadata = deepcopy() if callable(deepcopy) else copy.copy(metadata)
        self._closing = False
        # Bind the metadata to the source book at job start. The selected row can
        # change while this background translation is running or when Calibre
        # refreshes its library view.
        self._source_book_id = source_book_id
        self._source_metadata = source_metadata
        self._last_run = (
            source,
            settings,
            limit_units,
            dry_run,
            source_book_id,
            source_metadata,
        )
        self._output_mode = settings.output_mode
        self._target_language = settings.target_language
        self._output_format = settings.output_format.upper()
        key_provider = provider_from_settings(settings, None)
        try:
            from epub_dual_language.models import resolve_api_key
        except ImportError:
            from .core.models import resolve_api_key

        api_key, _credential_source = resolve_api_key(
            key_provider,
            saved_key=saved_key_for_settings(settings),
        )
        provider = provider_from_settings(settings, api_key)
        options = options_from_settings(
            settings,
            dry_run=dry_run,
            limit_units=limit_units,
        )
        output_dir = Path(settings.output_directory) if settings.output_directory else source.parent
        output = output_path_for(
            output_dir / source.name,
            settings.target_language,
            naming=settings.output_naming,
        )
        output = output.with_suffix("." + self._output_format.lower())
        self._replace_book_id = None
        source_title = getattr(source_metadata, "title", None) or source.stem
        if settings.output_mode == "library":
            collision = self._resolve_library_collision(
                source_title, settings.target_language
            )
            if collision is None:
                return
            self._library_title, self._replace_book_id = collision
            output = Path(tempfile.gettempdir()) / output.name
        else:
            output = self._resolve_file_collision(output)
            if output is None:
                return
        self._output_path = output
        self._translation_active = True

        self._cancellation = CancellationToken()
        self._finishing = False
        self._progress_dialog = QProgressDialog("Preparing translation…", "Cancel", 0, 0, self.gui)
        self._progress_dialog.setWindowTitle("EPUB Dual Language")
        self._progress_dialog.setAutoClose(False)
        self._progress_dialog.canceled.connect(self._cancel_requested)
        self._progress_dialog.show()
        self._thread = QThread(self.gui)
        self._worker = TranslationWorker(
            source, output, options, provider, self._cancellation, overwrite=True
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._update_progress)
        self._worker.finished.connect(self._translation_finished)
        self._worker.failed.connect(self._translation_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.start()

    def _update_progress(self, progress: TranslationProgress):
        if getattr(self, "_closing", False):
            return
        if progress.total:
            self._progress_dialog.setRange(0, progress.total)
            self._progress_dialog.setValue(progress.completed)
        message = progress.message or progress.stage.replace("-", " ").title()
        timing = f"Time: {_format_duration(progress.elapsed_seconds)}"
        if progress.remaining_seconds is not None:
            estimated_total = progress.elapsed_seconds + progress.remaining_seconds
            timing += f" / ~{_format_duration(estimated_total)}"
        usage = progress.prompt_tokens + progress.completion_tokens
        if progress.cost_usd is not None:
            estimated_total_cost = progress.cost_usd
            if progress.estimated_remaining_cost_usd is not None:
                estimated_total_cost += progress.estimated_remaining_cost_usd
            timing += (
                f"\nCost: ${progress.cost_usd:.4f} / "
                f"~${estimated_total_cost:.4f}"
            )
        elif usage:
            timing += f"\nTokens: {usage:,}"
        self._progress_dialog.setLabelText(f"{message}\n{timing}")

    def _cancel_requested(self):
        if getattr(self, "_finishing", False):
            return
        self._cancellation.cancel()
        self._progress_dialog.setCancelButton(None)
        self._progress_dialog.setLabelText(
            "Cancelling... an active HTTP request may wait until its timeout."
        )

    def _close_progress_dialog(self):
        self._finishing = True
        dialog = getattr(self, "_progress_dialog", None)
        if dialog is None:
            return
        try:
            dialog.canceled.disconnect(self._cancel_requested)
        except (TypeError, RuntimeError):
            pass
        dialog.close()

    def _translation_finished(self, result):
        self._close_progress_dialog()
        self._translation_active = False
        if getattr(self, "_closing", False):
            self._remove_temporary_output()
            return
        if self._cancellation.is_cancelled:
            self._remove_temporary_output()
            QMessageBox.information(self.gui, "Translation cancelled", "No library changes were made.")
            return
        if self._last_output_should_enter_library(result.output_path):
            try:
                # Calibre exposes a legacy facade as ``current_db``.  The
                # tuple-based add_books API is provided by its modern cache;
                # use that boundary so the plugin works across current
                # Calibre releases without mixing incompatible signatures.
                db = getattr(self.gui.current_db, "new_api", self.gui.current_db)
                # Use the metadata snapshot captured for the exact source book at
                # job start, never the row that happens to be selected now.
                if self._replace_book_id is not None:
                    db.add_format(
                        self._replace_book_id,
                        self._output_format,
                        str(result.output_path),
                        replace=True,
                    )
                    self._refresh_library_view_after_add(1)
                    self._remove_temporary_output()
                    QMessageBox.information(
                        self.gui,
                        "Translation complete",
                        f'Replaced the {self._output_format} format of "{self._library_title}".\n\n'
                        f"{_result_summary(result)}",
                    )
                    return
                mi = self._source_metadata
                deepcopy = getattr(mi, "deepcopy", None)
                translated_mi = deepcopy() if callable(deepcopy) else copy.copy(mi)
                translated_mi.title = self._library_title
                try:
                    from calibre.utils.localization import langnames_to_langcodes

                    translated_mi.languages = langnames_to_langcodes([self._target_language]).values()
                    translated_mi.languages = list(translated_mi.languages)
                except (ImportError, TypeError, ValueError):
                    translated_mi.languages = [self._target_language]
                ids, _duplicates = db.add_books(
                    [(translated_mi, {self._output_format: str(result.output_path)})],
                    add_duplicates=True,
                    preserve_uuid=False,
                )
                if not ids:
                    raise RuntimeError("Calibre did not create a new book record.")
                self._refresh_library_view_after_add(len(ids))
            except Exception as exc:
                self._remove_temporary_output()
                self._show_error("The EPUB was created, but Calibre could not add it as a new book.", "library", str(exc))
                return
            self._remove_temporary_output()
            title = getattr(translated_mi, "title", None) or "the translated EPUB"
            QMessageBox.information(
                self.gui,
                "Translation complete",
                f'Added "{title}" to the Calibre library as a separate '
                f'{self._output_format} book.\n\n{_result_summary(result)}',
            )
            return
        QMessageBox.information(
            self.gui,
            "Translation complete",
            f"Wrote {result.output_path}\n\n{_result_summary(result)}",
        )

    def _resolve_library_collision(self, source_title, target_language):
        db = getattr(self.gui.current_db, "new_api", self.gui.current_db)
        base_title = f"{source_title} (Dual {target_language})"
        titles = {
            book_id: str(db.field_for("title", book_id, "") or "")
            for book_id in db.all_book_ids()
        }
        exact_id = next(
            (book_id for book_id, title in titles.items() if title.casefold() == base_title.casefold()),
            None,
        )
        if exact_id is None:
            return base_title, None
        choice = self._collision_choice(
            f'A Calibre book named "{base_title}" already exists.',
            "Keep both creates a new version; Overwrite replaces the existing book's selected format.",
        )
        if choice == "cancel":
            return None
        if choice == "overwrite":
            return base_title, exact_id
        return next_dual_title(source_title, target_language, titles.values()), None

    def _resolve_file_collision(self, output):
        if not output.exists():
            return output
        choice = self._collision_choice(
            f'An output file named "{output.name}" already exists.',
            "Keep both creates a versioned filename; Overwrite replaces the existing file.",
        )
        if choice == "cancel":
            return None
        if choice == "overwrite":
            return output
        return next_versioned_path(output)

    def _collision_choice(self, text, detail):
        box = QMessageBox(self.gui)
        box.setWindowTitle("Bilingual ebook already exists")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(text)
        box.setInformativeText(detail)
        keep_button = box.addButton("Keep both", QMessageBox.ButtonRole.AcceptRole)
        overwrite_button = box.addButton("Overwrite", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(keep_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_button:
            return "keep"
        if clicked is overwrite_button:
            return "overwrite"
        assert clicked is cancel_button or clicked is None
        return "cancel"

    def _refresh_library_view_after_add(self, count):
        """Refresh Calibre's model after a main-thread database insertion.

        ``Cache.add_books`` updates the database, but the table model needs an
        explicit refresh before the new record becomes visible.  This method
        is deliberately best-effort: a refresh failure must not turn a
        successful database commit into a misleading insertion failure.
        """
        try:
            model = self.gui.library_view.model()
            models = [model]
            source_model = getattr(model, "sourceModel", None)
            if callable(source_model):
                source = source_model()
                if source is not None:
                    models.append(source)
            for candidate in models:
                refresh = getattr(candidate, "refresh", None)
                if callable(refresh):
                    refresh()
                    return
                books_added = getattr(candidate, "books_added", None)
                if callable(books_added):
                    books_added(count)
                    return
        except Exception:
            return

    def _last_output_should_enter_library(self, output_path):
        return self._output_mode == "library"

    def _translation_failed(self, detail):
        self._close_progress_dialog()
        self._translation_active = False
        self._remove_temporary_output()
        if getattr(self, "_closing", False):
            return
        if self._cancellation.is_cancelled:
            QMessageBox.information(self.gui, "Translation cancelled", "No library changes were made.")
            return
        self._show_error(detail.summary, detail.stage, detail.sanitized_text())

    def _remove_temporary_output(self):
        if getattr(self, "_output_mode", None) != "library":
            return
        path = getattr(self, "_output_path", None)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _show_error(self, summary, stage, detail):
        box = QMessageBox(self.gui)
        box.setWindowTitle("EPUB Dual Language error")
        box.setIcon(QMessageBox.Icon.Critical)
        box.setText(summary)
        box.setDetailedText(f"Stage: {stage}\n{sanitize_diagnostics(detail)}")
        log_path = Path(tempfile.gettempdir()) / "epub-dual-language-diagnostics.txt"
        log_path.write_text(
            sanitize_diagnostics(f"Stage: {stage}\n{detail}"),
            encoding="utf-8",
        )
        open_button = box.addButton("Open log", QMessageBox.ButtonRole.ActionRole)
        copy_button = box.addButton("Copy sanitized diagnostics", QMessageBox.ButtonRole.ActionRole)
        bug_button = box.addButton("Report bug", QMessageBox.ButtonRole.ActionRole)
        retry_button = None
        if stage in {"translation", "prepared", "translating"} and getattr(self, "_last_run", None) is not None and not self._cancellation.is_cancelled:
            retry_button = box.addButton("Retry", QMessageBox.ButtonRole.ActionRole)
        close_button = box.addButton(QMessageBox.StandardButton.Close)
        while True:
            box.exec()
            clicked = box.clickedButton()
            if clicked is None or clicked is close_button:
                return
            if retry_button is not None and clicked is retry_button:
                self._start_translation(*self._last_run)
                return
            if clicked is open_button:
                from qt.core import QDesktopServices

                opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path)))
                box.setInformativeText(
                    "Opened the diagnostic log." if opened else "Could not open the diagnostic log."
                )
            elif clicked is copy_button:
                from qt.core import QApplication

                QApplication.clipboard().setText(sanitize_diagnostics(detail))
                box.setInformativeText("Sanitized diagnostics copied to the clipboard.")
            elif clicked is bug_button:
                from qt.core import QDesktopServices

                opened = QDesktopServices.openUrl(QUrl(BUG_URL))
                box.setInformativeText(
                    "Opened the bug-report page." if opened else "Could not open the bug-report page."
                )

    def shutting_down(self):
        self._closing = True
        if getattr(self, "_cancellation", None) is not None:
            self._cancellation.cancel()


def _format_duration(seconds):
    if seconds is None:
        return "calculating"
    seconds = max(0, int(seconds))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _result_summary(result):
    lines = [f"Total time: {_format_duration(result.elapsed_seconds)}"]
    if result.prompt_tokens or result.completion_tokens:
        lines.append(
            f"Tokens: {result.prompt_tokens:,} input + "
            f"{result.completion_tokens:,} output"
        )
    lines.append(
        f"Cost: ${result.cost_usd:.4f}"
        if result.cost_usd is not None
        else "Cost: not reported by the provider"
    )
    return "\n".join(lines)

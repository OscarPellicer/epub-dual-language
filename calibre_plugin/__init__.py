"""Calibre plugin metadata; deliberately free of Qt imports."""

try:
    from calibre.customize import InterfaceActionBase
except ImportError:  # Allows source-level packaging/config tests without Calibre.
    class InterfaceActionBase:  # type: ignore[no-redef]
        pass

try:
    from epub_dual_language.version import VERSION
except ImportError:  # The build nests the shared core under this plugin namespace.
    from .core.version import VERSION


def plugin_cli_arguments(args, plugin_name):
    """Remove the program-name element Calibre prepends to ``cli_main`` args."""
    values = list(args)
    if values and values[0] == plugin_name:
        return values[1:]
    return values


class EpubDualLanguagePlugin(InterfaceActionBase):
    name = "EPUB Dual Language"
    description = "Create a separate bilingual ebook from a selected Calibre book."
    supported_platforms = ["windows", "osx", "linux"]
    author = "Oscar Pellicer"
    version = VERSION
    minimum_calibre_version = (7, 0, 0)
    actual_plugin = "calibre_plugins.epub_dual_language.ui:EpubDualLanguageAction"

    def is_customizable(self):
        return True

    def config_widget(self):
        from calibre_plugins.epub_dual_language.dialogs.settings import SettingsWidget

        return SettingsWidget()

    def save_settings(self, config_widget):
        config_widget.save_settings()
        if getattr(self, "actual_plugin_", None) is not None:
            self.actual_plugin_.apply_settings()

    def cli_main(self, args):
        """Run a credential-free packaged-plugin smoke test via calibre-debug."""
        import argparse

        parser = argparse.ArgumentParser(
            prog="calibre-debug -r 'EPUB Dual Language' --",
            description="Create a dry-run dual-language ebook using the installed plugin.",
        )
        parser.add_argument("input_epub")
        parser.add_argument("output_epub")
        parser.add_argument("target_language")
        parser.add_argument("--limit-units", type=int, default=10)
        parser.add_argument("--overwrite", action="store_true")
        options = parser.parse_args(plugin_cli_arguments(args, self.name))

        from pathlib import Path
        from calibre_plugins.epub_dual_language.core.models import TranslationOptions
        from calibre_plugins.epub_dual_language.core.service import TranslationService

        result = TranslationService().translate(
            Path(options.input_epub),
            Path(options.output_epub),
            options=TranslationOptions(
                source_language=None,
                target_language=options.target_language,
                limit_units=options.limit_units,
                dry_run=True,
            ),
            overwrite=options.overwrite,
        )
        print(f"Wrote {result.output_path}")
        print(f"Translated units: {result.translated_units}")

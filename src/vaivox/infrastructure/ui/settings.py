"""Modal dialog for runtime-editable VAIVOX settings.

ttkbootstrap and tkinter are imported lazily inside the constructor so the module
imports without the UI stack installed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from vaivox.domain.commands.languages import LANGUAGES
from vaivox.infrastructure.llm.factory import (
    PROVIDERS,
    ModelSettings,
    check_model_settings,
)
from vaivox.infrastructure.llm.language_settings import (
    LanguageSettings,
    check_language_settings,
)

if TYPE_CHECKING:
    from ttkbootstrap import Window


class VaivoxSettings:
    """Show a modal that edits phrase-snap, AI fallback, and diagnostic settings."""

    def __init__(
        self,
        root: Window,
        required_score: float,
        verbose_f10_logging: bool,
        model_settings: ModelSettings,
        language_settings: LanguageSettings,
        save_settings: Callable[[float, bool, ModelSettings, LanguageSettings], bool],
    ) -> None:
        """Build and display the settings modal.

        Args:
            root: The parent application window.
            required_score: The current ``snap_high`` threshold.
            verbose_f10_logging: The current ``mission_f10_verbose_logging`` flag.
            model_settings: The current AI fallback settings.
            language_settings: The other languages the pilot speaks.
            save_settings: Callback invoked with ``(score, verbose_f10_logging,
                model_settings, language_settings)`` on OK; returns ``True``
                when the settings were saved (closing the modal).
        """
        from tkinter import LEFT, BooleanVar, StringVar, font

        from ttkbootstrap import (
            Button,
            Checkbutton,
            Combobox,
            Entry,
            Frame,
            Label,
            Toplevel,
        )

        self.save_settings = save_settings

        modal_width = 560
        modal = Toplevel(
            title="Settings",
            transient=root,
        )
        modal.withdraw()
        # Packed first, so a small screen can never push the buttons out of the window.
        button_frame = Frame(modal)
        button_frame.pack(side="bottom", pady=(14, 20), padx=16, fill="x")

        score = StringVar(value=f"{required_score:.1f}")
        verbose = BooleanVar(value=verbose_f10_logging)
        error = StringVar(value="")
        custom_font = font.Font(family="GG Sans", size=11)

        score_frame = Frame(modal)
        score_frame.pack(pady=(22, 8), padx=16, fill="x")
        Label(score_frame, text="Phrase snap required score").pack(side=LEFT, padx=5)
        Entry(score_frame, textvariable=score, font=custom_font, width=8).pack(side=LEFT, padx=5)

        verbose_frame = Frame(modal)
        verbose_frame.pack(pady=(4, 8), padx=16, fill="x")
        Checkbutton(
            verbose_frame,
            text="Verbose F10 command-pull logging",
            variable=verbose,
            bootstyle="round-toggle",
        ).pack(side=LEFT, padx=5)

        ai_enabled = BooleanVar(value=model_settings.enabled)
        provider = StringVar(value=model_settings.provider)
        ai_model = StringVar(value=model_settings.model)
        base_url = StringVar(value=model_settings.base_url)
        key_env = StringVar(value=model_settings.api_key_env)

        ai_frame = Frame(modal)
        ai_frame.pack(pady=(12, 0), padx=21, fill="x")
        ai_frame.columnconfigure(1, weight=1)
        Checkbutton(
            ai_frame,
            text="AI fallback when VoiceAttack does not know the command",
            variable=ai_enabled,
            bootstyle="round-toggle",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        Label(
            ai_frame,
            text="Sends the unrecognized sentence and up to a few dozen of your command names "
            "to this provider.",
            wraplength=modal_width - 60,
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        Label(ai_frame, text="Provider").grid(row=2, column=0, sticky="w", pady=3)
        Combobox(
            ai_frame, textvariable=provider, values=list(PROVIDERS), state="readonly", width=16
        ).grid(row=2, column=1, sticky="w", padx=(10, 0))
        rows = (
            ("Model", ai_model),
            ("Address (optional)", base_url),
            ("Key variable (optional)", key_env),
        )
        for row, (caption, variable) in enumerate(rows, start=3):
            Label(ai_frame, text=caption).grid(row=row, column=0, sticky="w", pady=3)
            Entry(ai_frame, textvariable=variable).grid(
                row=row, column=1, sticky="ew", padx=(10, 0), pady=3
            )
        hint = StringVar()
        Label(ai_frame, textvariable=hint, wraplength=modal_width - 60, justify="left").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        def show_hint(*_: object) -> None:
            preset = PROVIDERS.get(provider.get())
            if preset is None:
                hint.set("")
                return
            model_hint = (
                f"Empty model: {preset.default_model}."
                if preset.default_model
                else "Type the model name as the provider writes it."
            )
            key_hint = f" Key read from {preset.api_key_env}." if preset.api_key_env else ""
            hint.set(model_hint + key_hint)

        provider.trace_add("write", show_hint)
        show_hint()

        translate = BooleanVar(value=language_settings.enabled)
        spoken = {code: BooleanVar(value=code in language_settings.codes) for code in LANGUAGES}
        Checkbutton(
            ai_frame,
            text="I also speak another language, alone or mixed with English",
            variable=translate,
            bootstyle="round-toggle",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(16, 6))
        Label(
            ai_frame,
            text="Sends your list of command names to the provider once per language, to "
            "translate it. This is billed like any other request.",
            wraplength=modal_width - 60,
            justify="left",
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(0, 6))
        language_frame = Frame(ai_frame)
        language_frame.grid(row=9, column=0, columnspan=2, sticky="w")
        for index, (code, chosen_language) in enumerate(spoken.items()):
            Checkbutton(language_frame, text=LANGUAGES[code].name, variable=chosen_language).grid(
                row=index // 4, column=index % 4, sticky="w", padx=(0, 16), pady=3
            )

        Label(
            modal,
            textvariable=error,
            bootstyle="danger",
            wraplength=modal_width - 40,
            justify="left",
        ).pack(pady=(8, 0), padx=20, anchor="w")

        def save() -> None:
            raw_score = score.get().strip().replace(",", ".")
            try:
                parsed = float(raw_score)
            except ValueError:
                error.set("Enter a score from 0 to 100.")
                return
            if not 0.0 <= parsed <= 100.0:
                error.set("Enter a score from 0 to 100.")
                return
            chosen = replace(
                model_settings,
                enabled=bool(ai_enabled.get()),
                provider=provider.get().strip(),
                model=ai_model.get().strip(),
                base_url=base_url.get().strip(),
                api_key_env=key_env.get().strip(),
            )
            problem = check_model_settings(chosen)
            if problem is not None:
                error.set(f"AI fallback: {problem}")
                return
            languages = LanguageSettings(
                enabled=bool(translate.get()),
                codes=tuple(code for code, selected in spoken.items() if selected.get()),
            )
            problem = check_language_settings(languages, ai_enabled=chosen.enabled)
            if problem is not None:
                error.set(problem)
                return
            if self.save_settings(parsed, bool(verbose.get()), chosen, languages):
                modal.destroy()

        Button(
            button_frame,
            text="Ok",
            style="primary.TButton",
            command=save,
        ).pack(side=LEFT, padx=10)
        Button(
            button_frame,
            text="Cancel",
            style="secondary.TButton",
            command=modal.destroy,
        ).pack(side=LEFT, padx=10)

        # Sized from the content: a fixed height would cut it off when Windows enlarges text.
        # The extra height leaves room for a two-line error message.
        modal.update_idletasks()
        width = max(modal_width, modal.winfo_reqwidth())
        height = min(modal.winfo_reqheight() + 40, modal.winfo_screenheight() - 80)
        x = root.winfo_x() + (root.winfo_width() - width) // 2
        y = max(0, root.winfo_y() + (root.winfo_height() - height) // 2)
        modal.geometry(f"{width}x{height}+{x}+{y}")
        modal.deiconify()
        modal.grab_set()

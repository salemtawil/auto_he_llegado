from __future__ import annotations

import contextlib

from tkinter import messagebox

import customtkinter as ctk

from core.models import LocalConfig
from ui.repintado import VentanaEmergente
from ui.shared.sonido import (
    clave_de_sonido,
    nombre_de_sonido,
    nombres_de_sonido,
    normalizar_volumen,
    sonar_exito,
)
from ui.theme import (
    ACCENT,
    ON_ACCENT,
    ACCENT_HOVER,
    APP_BG,
    BORDER,
    CARD_BG,
    ERROR,
    NEUTRAL_BUTTON,
    NEUTRAL_BUTTON_HOVER,
    TEXT_MUTED,
    TEXT_PRIMARY,
    THEME_OPTIONS,
)


class SettingsDialog(VentanaEmergente):
    def __init__(
        self,
        master,
        config: LocalConfig,
        on_save,
        on_reset_google=None,
        **kwargs,
    ) -> None:
        super().__init__(master, fg_color=APP_BG, **kwargs)
        self._on_save = on_save
        self._on_reset_google = on_reset_google
        self._initial_data = {
            "agent_name": config.agent_name,
            "automation_version": (
                "v2 (optimizada)" if config.automation_version == "v2" else "v1 (estable)"
            ),
            "keep_browser_open": "si" if config.keep_browser_open else "no",
            "browser_window": f"{config.browser_window_width}x{config.browser_window_height}",
            "browser_zoom": f"{config.browser_zoom_percent}%",
            "page_timeout_seconds": str(config.page_timeout_seconds),
            "action_timeout_seconds": str(config.action_timeout_seconds),
            "max_selfie_retries": str(config.max_selfie_retries),
            # Sin esta clave el formulario parecia SIEMPRE modificado: Guardar
            # salia activo y Cancelar preguntaba por cambios que no habia.
            "visible_process_slots": str(config.visible_process_slots),
            "theme_mode": config.theme_mode,
            "success_sound": nombre_de_sonido(config.success_sound),
            "success_sound_volume": str(normalizar_volumen(config.success_sound_volume)),
        }
        self.title("Configuracion")
        self.geometry("460x620")
        self.minsize(400, 340)
        self.resizable(True, True)
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._handle_cancel)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        container = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            corner_radius=18,
            border_width=1,
            border_color=BORDER,
        )
        container.grid(row=0, column=0, padx=14, pady=14, sticky="nsew")
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(0, weight=1)

        body = ctk.CTkScrollableFrame(
            container,
            fg_color="transparent",
            corner_radius=0,
        )
        body.grid(row=0, column=0, padx=0, pady=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=1)

        title = ctk.CTkLabel(
            body,
            text="Configuracion local",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        title.grid(row=0, column=0, padx=16, pady=(16, 6), sticky="w")

        subtitle = ctk.CTkLabel(
            body,
            text=(
                "Estos valores se guardan localmente solo cuando confirmas con "
                "'Guardar cambios'. Si cancelas, no se persiste nada."
            ),
            text_color=TEXT_MUTED,
            justify="left",
            wraplength=340,
            font=ctk.CTkFont(size=12),
        )
        subtitle.grid(row=1, column=0, padx=16, pady=(0, 12), sticky="ew")

        self.agent_entry = self._build_entry(
            body,
            row=2,
            label="Nombre del agente",
            placeholder="Nombre del agente",
        )
        self.agent_entry.insert(0, config.agent_name)

        self.keep_browser_open_menu = self._build_option_menu(
            body,
            row=4,
            label="dejar navegador abierto al terminar",
            values=["si", "no"],
        )
        self.keep_browser_open_menu.set("si" if config.keep_browser_open else "no")

        # Aqui habia un selector "motor de flujo" con la opcion "Extension".
        # El motor de extension esta muerto: elegirlo no cambia el resultado
        # (acaba cayendo al tradicional) pero si cuesta 5 segundos fijos de
        # espera del service worker en cada lanzamiento, y arrastra un perfil
        # de Chrome desechable por corrida. Se quita del menu para que nadie lo
        # active sin querer; `LocalConfigService` ademas devuelve a
        # "traditional" cualquier configuracion que lo tuviera guardado.

        self.browser_window_entry = self._build_entry(
            body,
            row=22,
            label="tamano del navegador (ancho x alto)",
            placeholder="1440x960",
        )
        self.browser_window_entry.insert(
            0, f"{config.browser_window_width}x{config.browser_window_height}"
        )

        self.browser_zoom_menu = self._build_option_menu(
            body,
            row=24,
            label="zoom del navegador",
            values=["100%", "90%", "80%", "75%", "67%", "63%", "50%"],
        )
        self.browser_zoom_menu.set(f"{config.browser_zoom_percent}%")

        self.automation_version_menu = self._build_option_menu(
            body,
            row=8,
            label="version de automatizaciones",
            values=["v1 (estable)", "v2 (optimizada)"],
        )
        self.automation_version_menu.set(
            "v2 (optimizada)" if config.automation_version == "v2" else "v1 (estable)"
        )

        self.page_timeout_entry = self._build_entry(
            body,
            row=12,
            # No es el timeout de la foto: es el timeout general de pagina, y
            # ademas es el suelo de la espera de bloque. Subirlo "para darle
            # mas tiempo a la foto" alarga todo el flujo.
            label="timeout general de pagina y espera de bloque",
            placeholder="180",
        )
        self.page_timeout_entry.insert(0, str(config.page_timeout_seconds))

        self.action_timeout_entry = self._build_entry(
            body,
            row=14,
            # Tampoco es solo la respuesta final: es el timeout de accion.
            label="timeout general de acciones",
            placeholder="180",
        )
        self.action_timeout_entry.insert(0, str(config.action_timeout_seconds))

        self.max_selfie_retries_entry = self._build_entry(
            body,
            row=16,
            label="Máximo de reintentos de selfie",
            placeholder="10, 0 o -1 para ilimitado",
        )
        self.max_selfie_retries_entry.insert(0, str(config.max_selfie_retries))

        # Cuantos paneles se dibujan. No limita cuantos procesos puede lanzar
        # el agente -eso son los paneles que existan-, solo cuantas tarjetas
        # se ven: con una o dos, cada una respira.
        self.visible_slots_menu = self._build_option_menu(
            body,
            row=26,
            label="paneles de proceso visibles",
            values=["1", "2", "3", "4"],
        )
        self.visible_slots_menu.set(str(config.visible_process_slots))

        self.theme_menu = self._build_option_menu(
            body,
            row=20,
            label="tema",
            values=THEME_OPTIONS,
        )
        self.theme_menu.set(config.theme_mode)

        # Sonido al terminar bien. "Probar" suena lo elegido aunque aun no
        # se haya guardado: elegir de oido sin probar no tiene sentido.
        sonido_label = ctk.CTkLabel(
            body,
            text="sonido al terminar bien",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        sonido_label.grid(row=28, column=0, padx=16, pady=(4, 6), sticky="w")
        fila_sonido = ctk.CTkFrame(body, fg_color="transparent")
        fila_sonido.grid(row=29, column=0, padx=16, pady=(0, 10), sticky="ew")
        fila_sonido.grid_columnconfigure(0, weight=1)
        self.success_sound_menu = ctk.CTkOptionMenu(
            fila_sonido,
            values=nombres_de_sonido(),
            corner_radius=12,
            height=34,
            dynamic_resizing=False,
            anchor="w",
            font=ctk.CTkFont(size=13),
            dropdown_font=ctk.CTkFont(size=13),
        )
        self.success_sound_menu.grid(row=0, column=0, sticky="ew")
        self.success_sound_menu.set(nombre_de_sonido(config.success_sound))
        self.test_sound_button = ctk.CTkButton(
            fila_sonido,
            text="Probar",
            command=self._handle_test_sound,
            width=84,
            height=34,
            corner_radius=12,
            fg_color="transparent",
            hover_color=ACCENT_HOVER,
            border_width=1,
            border_color=ACCENT,
            text_color=ACCENT,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.test_sound_button.grid(row=0, column=1, padx=(8, 0))

        # Volumen: el numero al lado, para saber cuanto es sin adivinar por
        # la posicion de la barra. Probar usa este valor aunque no se guarde.
        fila_volumen = ctk.CTkFrame(body, fg_color="transparent")
        fila_volumen.grid(row=30, column=0, padx=16, pady=(0, 16), sticky="ew")
        fila_volumen.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            fila_volumen,
            text="volumen",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, padx=(0, 12), sticky="w")
        self.success_sound_volume_slider = ctk.CTkSlider(
            fila_volumen,
            from_=0,
            to=100,
            number_of_steps=20,
            command=self._handle_volume_change,
        )
        self.success_sound_volume_slider.grid(row=0, column=1, sticky="ew")
        self.success_sound_volume_label = ctk.CTkLabel(
            fila_volumen,
            text="",
            width=48,
            anchor="e",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_PRIMARY,
        )
        self.success_sound_volume_label.grid(row=0, column=2, padx=(8, 0))
        volumen_inicial = normalizar_volumen(config.success_sound_volume)
        self.success_sound_volume_slider.set(volumen_inicial)
        self._mostrar_volumen(volumen_inicial)
        self._wire_dirty_tracking()

        footer = ctk.CTkFrame(
            container,
            fg_color=CARD_BG,
            corner_radius=0,
            border_width=1,
            border_color=BORDER,
        )
        footer.grid(row=1, column=0, padx=0, pady=0, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)

        # El error de un campo se ve aqui, encima de los botones.
        self.error_label = ctk.CTkLabel(
            footer,
            text="",
            text_color=ERROR,
            font=ctk.CTkFont(size=12, weight="bold"),
            justify="left",
            wraplength=360,
        )
        self.error_label.grid(row=0, column=0, padx=16, pady=(10, 0), sticky="w")
        self.error_label.grid_remove()

        if self._on_reset_google is not None:
            # La verificacion de Google se pide UNA vez por equipo y luego no
            # vuelve a salir. Eso esta bien hasta que se queda a medias -la
            # ventana se cerro sin querer, el navegador no abrio- y entonces
            # no habia forma de volver a empezar sin entrar a mano en la
            # carpeta de datos. Este boton es esa forma.
            self.reset_google_button = ctk.CTkButton(
                footer,
                text="Reiniciar verificacion de Google",
                command=self._handle_reset_google,
                height=38,
                corner_radius=12,
                fg_color="transparent",
                hover_color=ACCENT_HOVER,
                border_width=1,
                border_color=ACCENT,
                text_color=ACCENT,
                font=ctk.CTkFont(size=13, weight="bold"),
            )
            self.reset_google_button.grid(row=2, column=0, padx=16, pady=(16, 0), sticky="ew")

            self.reset_google_hint = ctk.CTkLabel(
                footer,
                text=(
                    "Olvida la cuenta de Google guardada. La proxima vez que"
                    " subas un video volvera a pedirla."
                ),
                text_color=TEXT_MUTED,
                font=ctk.CTkFont(size=11),
                justify="left",
                wraplength=360,
            )
            self.reset_google_hint.grid(row=3, column=0, padx=16, pady=(8, 0), sticky="w")

        actions = ctk.CTkFrame(footer, fg_color="transparent")
        actions.grid(row=4, column=0, padx=16, pady=16, sticky="ew")
        actions.grid_columnconfigure(0, weight=1)
        actions.grid_columnconfigure(1, weight=1)

        cancel_button = ctk.CTkButton(
            actions,
            text="Cancelar / Cerrar",
            command=self._handle_cancel,
            height=36,
            corner_radius=12,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        cancel_button.grid(row=0, column=0, padx=(0, 8), sticky="ew")

        save_button = ctk.CTkButton(
            actions,
            text="Guardar cambios",
            command=self._handle_save,
            height=36,
            corner_radius=12,
            fg_color=ACCENT,
            text_color=ON_ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        save_button.grid(row=0, column=1, padx=(8, 0), sticky="ew")
        self.save_button = save_button
        self._sync_save_button_state()

    def _build_entry(
        self,
        master,
        *,
        row: int,
        label: str,
        placeholder: str,
    ) -> ctk.CTkEntry:
        label_widget = ctk.CTkLabel(
            master,
            text=label,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        label_widget.grid(row=row, column=0, padx=16, pady=(4, 6), sticky="w")

        entry = ctk.CTkEntry(
            master,
            placeholder_text=placeholder,
            corner_radius=12,
            height=34,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=13),
        )
        entry.grid(row=row + 1, column=0, padx=16, sticky="ew")
        return entry

    def _build_option_menu(
        self,
        master,
        *,
        row: int,
        label: str,
        values: list[str],
    ) -> ctk.CTkOptionMenu:
        label_widget = ctk.CTkLabel(
            master,
            text=label,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        label_widget.grid(row=row, column=0, padx=16, pady=(4, 6), sticky="w")

        menu = ctk.CTkOptionMenu(
            master,
            values=values,
            corner_radius=12,
            height=34,
            dynamic_resizing=False,
            anchor="w",
            font=ctk.CTkFont(size=13),
            dropdown_font=ctk.CTkFont(size=13),
        )
        menu.grid(row=row + 1, column=0, padx=16, sticky="ew")
        return menu

    def _wire_dirty_tracking(self) -> None:
        self.agent_entry.bind("<KeyRelease>", self._handle_dirty_state_change)
        self.keep_browser_open_menu.configure(command=self._handle_theme_change)
        self.browser_window_entry.bind("<KeyRelease>", self._handle_dirty_state_change)
        self.browser_zoom_menu.configure(command=self._handle_theme_change)
        self.automation_version_menu.configure(command=self._handle_theme_change)
        self.page_timeout_entry.bind("<KeyRelease>", self._handle_dirty_state_change)
        self.action_timeout_entry.bind("<KeyRelease>", self._handle_dirty_state_change)
        self.max_selfie_retries_entry.bind("<KeyRelease>", self._handle_dirty_state_change)
        self.visible_slots_menu.configure(command=self._handle_theme_change)
        self.theme_menu.configure(command=self._handle_theme_change)
        self.success_sound_menu.configure(command=self._handle_theme_change)

    def _volumen_elegido(self) -> int:
        return normalizar_volumen(self.success_sound_volume_slider.get())

    def _mostrar_volumen(self, volumen: int) -> None:
        self.success_sound_volume_label.configure(
            text="mudo" if volumen == 0 else f"{volumen} %"
        )

    def _handle_volume_change(self, _value=None) -> None:
        self._mostrar_volumen(self._volumen_elegido())
        self._handle_dirty_state_change()

    def _handle_test_sound(self) -> None:
        sonar_exito(clave_de_sonido(self.success_sound_menu.get()), self._volumen_elegido())

    def _handle_theme_change(self, value: str) -> None:
        self._handle_dirty_state_change()

    def _handle_dirty_state_change(self, _event=None) -> None:
        self.error_label.grid_remove()
        self._sync_save_button_state()

    def set_error(self, message: str) -> None:
        self.error_label.configure(text=message)
        self.error_label.grid()

    def _sync_save_button_state(self) -> None:
        self.save_button.configure(state="normal" if self.has_unsaved_changes() else "disabled")

    def has_unsaved_changes(self) -> bool:
        return self._collect_form_data() != self._initial_data

    def _collect_form_data(self) -> dict[str, str]:
        return {
            "agent_name": self.agent_entry.get(),
            "automation_version": self.automation_version_menu.get(),
            "keep_browser_open": self.keep_browser_open_menu.get(),
            "browser_window": self.browser_window_entry.get(),
            "browser_zoom": self.browser_zoom_menu.get(),
            "page_timeout_seconds": self.page_timeout_entry.get(),
            "action_timeout_seconds": self.action_timeout_entry.get(),
            "max_selfie_retries": self.max_selfie_retries_entry.get(),
            "visible_process_slots": self.visible_slots_menu.get(),
            "theme_mode": self.theme_menu.get(),
            "success_sound": self.success_sound_menu.get(),
            "success_sound_volume": str(self._volumen_elegido()),
        }

    def _handle_reset_google(self) -> None:
        if self._on_reset_google is None:
            return
        texto = self._on_reset_google()
        # Se contesta en el propio boton: abrir otra ventana encima de
        # Ajustes para decir "listo" es mas estorbo que ayuda.
        with contextlib.suppress(Exception):
            self.reset_google_hint.configure(text=texto)

    def _handle_cancel(self) -> None:
        if self.has_unsaved_changes():
            should_discard = messagebox.askyesno(
                "Descartar cambios",
                "Hay cambios sin guardar. ¿Quieres cerrar sin guardar?",
                parent=self,
            )
            if not should_discard:
                return
        self.destroy()

    def _handle_save(self) -> None:
        self._on_save(self._collect_form_data())


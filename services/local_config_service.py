from __future__ import annotations

import json
import logging
import os
from contextlib import suppress
from pathlib import Path
from time import sleep

from config.paths import DEFAULT_CONFIG_DATA_DIR
from config.settings import Settings, get_settings
from core.models import LocalConfig


_LOG = logging.getLogger(__name__)


class LocalConfigService:
    # En Windows, OneDrive o el antivirus pueden sostener el fichero unos
    # milisegundos y `os.replace` da acceso denegado.
    _INTENTOS_DE_REEMPLAZO = 4
    _ESPERA_ENTRE_INTENTOS = 0.05

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._config_dir = self._settings.local_data_dir / "config"
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._config_path = self._config_dir / "main_app_config.json"

    @property
    def config_path(self) -> Path:
        return self._config_path

    def load(self) -> LocalConfig:
        if not self._config_path.exists():
            config = LocalConfig()
            self.save(config)
            return config
        try:
            return self._load_existing()
        except ValueError as exc:
            # JSON truncado, vacio o que no valida: sin esto la app no abre.
            apartado = self._config_path.with_name(self._config_path.name + ".corrupto")
            os.replace(self._config_path, apartado)
            _LOG.warning(
                "Configuracion local ilegible (%s); apartada en %s y se usan valores por defecto.",
                type(exc).__name__,
                apartado,
            )
            return self.save(LocalConfig())

    def _load_existing(self) -> LocalConfig:
        data = json.loads(self._config_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("La configuracion local no es un objeto JSON.")
        should_migrate = False
        if "agent_name_confirmed" not in data:
            agent_name = str(data.get("agent_name", "") or "").strip()
            data["agent_name_confirmed"] = bool(agent_name and agent_name.lower() != "agente local")
            should_migrate = True
        if "flow_engine" not in data:
            data["flow_engine"] = "traditional"
            should_migrate = True
        if str(data.get("flow_engine") or "").strip().lower() == "extension":
            # El motor de extension esta muerto y su opcion ya no esta en
            # Ajustes. Un agente que lo dejara guardado seguiria pagando los 5
            # segundos de espera del service worker en cada lanzamiento, sin
            # poder volver atras desde la interfaz.
            data["flow_engine"] = "traditional"
            should_migrate = True
        config = LocalConfig.model_validate(data)
        if should_migrate:
            self.save(config)
        return config

    def save(self, config: LocalConfig) -> LocalConfig:
        self._config_dir.mkdir(parents=True, exist_ok=True)
        contenido = json.dumps(config.model_dump(mode="json"), indent=2)
        temporal = self._config_path.with_suffix(self._config_path.suffix + ".tmp")
        temporal.write_text(contenido, encoding="utf-8")
        for intento in range(self._INTENTOS_DE_REEMPLAZO):
            try:
                os.replace(temporal, self._config_path)
                return config
            except OSError:
                if intento == self._INTENTOS_DE_REEMPLAZO - 1:
                    break
                sleep(self._ESPERA_ENTRE_INTENTOS)
        # Ultimo recurso, como LastResultService: escribir directo es mejor
        # que no guardar.
        self._config_path.write_text(contenido, encoding="utf-8")
        with suppress(OSError):
            temporal.unlink()
        return config

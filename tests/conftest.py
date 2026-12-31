"""Aisla la suite de los datos reales del operador.

Sin esto, 22 pruebas de `test_process_service.py` escribian en
`local_data/results` y pisaban el ultimo resultado de verdad. Los empaquetadores
ejecutan la suite, asi que pasaba en cada build.

La ruta se decide al importar `config.paths`, por eso se fija aqui, antes de que
ninguna prueba importe el proyecto. De paso, la suite deja de leer el `.env`
operativo: ninguna prueba debe depender de credenciales reales.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

if not os.environ.get("AUTO_HE_LLEGADO_RUNTIME_ROOT", "").strip():
    _raiz_temporal = tempfile.mkdtemp(prefix="ahl_pruebas_")
    os.environ["AUTO_HE_LLEGADO_RUNTIME_ROOT"] = _raiz_temporal
    atexit.register(shutil.rmtree, _raiz_temporal, ignore_errors=True)

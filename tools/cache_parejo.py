#!/usr/bin/env python3
"""Sale con 1 si los parquets de `knowledge/price_cache/` no terminan todos el mismo día.

`fetch_price_cache.py` conserva el caché previo del símbolo que falla y escribe los demás. Si
eso se publica, los fondos quedan detrás de sus acciones y `tools/mapa_riesgo.py` se niega a
calcular. Pasó el 19-dic-2026 (corrida 50516321569, commit `d750671`): ocho fondos YieldMax
se quedaron en el 11-dic y los otros nueve símbolos avanzaron al 18-dic.

Lo corre `.github/workflows/refresh-price-cache.yml` dentro del paso que commitea, antes del
`git add`.

Uso: python tools/cache_parejo.py [CARPETA]
"""
import glob
import os
import sys

import pandas as pd

CARPETA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "knowledge", "price_cache")


def ultimos_cierres(carpeta):
    """{símbolo: último día con cierre} por cada parquet de `carpeta`. El valor es None si el
    archivo no se puede leer o no trae ningún cierre."""
    fines = {}
    for ruta in sorted(glob.glob(os.path.join(carpeta, "*.parquet"))):
        simbolo = os.path.basename(ruta)[:-len(".parquet")]
        try:
            cierres = pd.read_parquet(ruta)["Close"].dropna()
            fines[simbolo] = pd.Timestamp(cierres.index.max()).date() if len(cierres) else None
        except Exception:
            fines[simbolo] = None
    return fines


def problema(fines):
    """Por qué no se puede publicar, o None si todos los símbolos terminan el mismo día."""
    if not fines:
        return "no hay ningún parquet que comprobar"
    ilegibles = sorted(s for s, fin in fines.items() if fin is None)
    if ilegibles:
        return "sin cierres que leer: " + ", ".join(ilegibles)
    ultimo = max(fines.values())
    atrasados = sorted(s for s, fin in fines.items() if fin != ultimo)
    if atrasados:
        return (f"el caché no termina el mismo día: {len(fines) - len(atrasados)} símbolo(s) al "
                f"{ultimo} y atrasados " + ", ".join(f"{s} {fines[s]}" for s in atrasados))
    return None


def main(argv):
    carpeta = argv[1] if len(argv) > 1 else CARPETA
    fines = ultimos_cierres(carpeta)
    motivo = problema(fines)
    if motivo:
        print(f"::error::{motivo}. No se publica.", file=sys.stderr)
        return 1
    print(f"Los {len(fines)} símbolos terminan el {max(fines.values())}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

import csv
import io
import json
import os
from collections import Counter
from flask import Flask, render_template, request
import requests

app = Flask(__name__)

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "")


def _resolver_modelo_groq():
    if GROQ_MODEL:
        return GROQ_MODEL

    try:
        resp = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            timeout=8,
        )
        resp.raise_for_status()
        modelos = [m.get("id", "") for m in resp.json().get("data", []) if m.get("id")]
        # Priorizamos modelos tipo gpt-oss si existen, si no el primero disponible
        for m in modelos:
            if "gpt-oss" in m.lower() or "oss" in m.lower():
                return m
        if modelos:
            return modelos[0]
    except requests.RequestException:
        pass

    return "gpt-oss-120b"
def _normalizar_titulo(texto):
    return "".join(
        ch.lower() for ch in (texto or "") if ch.isalnum() or ch.isspace()
    ).strip()

def recomendar_con_ia(filas, top_generos, promedio, titulos_vistos):
    if not GROQ_API_KEY:
        return {
            "error": "Falta configurar GROQ_API_KEY en las variables de entorno de Render."
        }

    favoritas = [
        f"{f['titulo']} ({f['anio']}) [{f['nota']}]"
        for f in sorted(filas, key=lambda x: x["nota"], reverse=True)[:10]
    ]
    peores = [
        f"{f['titulo']} ({f['anio']}) [{f['nota']}]"
        for f in sorted(filas, key=lambda x: x["nota"])[:3]
    ]
    generos_txt = (
        ", ".join(f"{g}" for g, _ in top_generos[:4])
        if top_generos
        else "variados"
    )

    muestra_vistos = [f["titulo"] for f in filas[:70]]
    excluidos_extra = set()
    modelo_activo = _resolver_modelo_groq()

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    for _ in range(5):
        evitar_lista = list(dict.fromkeys(muestra_vistos + list(excluidos_extra)))
        prompt = (
            "Recomienda UNA película que el usuario NO haya visto.\n"
            f"Media: {promedio}/10. Géneros top: {generos_txt}.\n"
            f"Favoritas: {', '.join(favoritas)}.\n"
            f"Bajas: {', '.join(peores)}.\n"
            f"No repetir: {', '.join(evitar_lista[:80])}.\n"
            'JSON exacto: {"titulo": "...", "anio": "YYYY", "genero": "...", "motivo": "explicación breve en español"}'
        )

        payload = {
            "model": modelo_activo,
            "temperature": 0.9,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Responde solo en JSON válido y en español."},
                {"role": "user", "content": prompt},
            ],
        }

        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            texto_json = data["choices"][0]["message"]["content"]
            resultado = json.loads(texto_json)
        except Exception as exc:
            return {"error": f"No se pudo obtener recomendación de la IA ({exc})."}

        titulo_rec = (resultado.get("titulo") or "").strip()
        if not titulo_rec:
            continue

        if _normalizar_titulo(titulo_rec) in titulos_vistos:
            excluidos_extra.add(titulo_rec)
            continue

        return {
            "titulo": titulo_rec,
            "anio": str(resultado.get("anio") or ""),
            "genero": str(resultado.get("genero") or ""),
            "motivo": (
                resultado.get("motivo") or "Encaja con tus valoraciones previas."
            ).strip(),
        }

    return {
        "error": "Tras varios intentos la IA volvió a sugerir películas de tu lista. Prueba de nuevo."
    }


def procesar_csv_imdb(archivo_storage):
    contenido = archivo_storage.stream.read().decode("utf-8-sig", errors="replace")
    if not contenido.strip():
        return None, "El archivo CSV está vacío."

    primera_linea = contenido.splitlines()[0]
    delimitador = ";" if primera_linea.count(";") > primera_linea.count(",") else ","

    lector = csv.DictReader(io.StringIO(contenido), delimiter=delimitador)
    if not lector.fieldnames:
        return None, "No se pudieron leer las cabeceras del CSV."

    campos = {nombre.strip(): nombre for nombre in lector.fieldnames if nombre}
    col_titulo = campos.get("Title") or campos.get("Título")
    col_nota = (
        campos.get("Your Rating")
        or campos.get("Tu puntuación")
        or campos.get("Rating")
    )
    col_anio = campos.get("Year") or campos.get("Año")
    col_generos = campos.get("Genres") or campos.get("Géneros")

    if not col_titulo or not col_nota:
        return (
            None,
            f"No encuentro las columnas 'Title' y 'Your Rating'. Columnas detectadas: {', '.join(campos.keys())}",
        )

    filas = []
    notas = []
    titulos_vistos = set()
    contador_generos = Counter()
    contador_anios = Counter()

    for fila in lector:
        titulo = (fila.get(col_titulo) or "").strip()
        nota_raw = (fila.get(col_nota) or "").strip().replace(",", ".")
        anio = (fila.get(col_anio) or "").strip() if col_anio else ""
        generos_raw = (fila.get(col_generos) or "").strip() if col_generos else ""

        if not titulo or not nota_raw:
            continue

        try:
            nota = float(nota_raw)
        except ValueError:
            continue

        titulos_vistos.add(_normalizar_titulo(titulo))
        notas.append(nota)
        if anio:
            contador_anios[anio] += 1

        if generos_raw and nota >= 7:
            for g in generos_raw.split(","):
                genero_limpio = g.strip()
                if genero_limpio:
                    contador_generos[genero_limpio] += 1

        filas.append({
            "titulo": titulo,
            "anio": anio,
            "nota": nota,
            "generos": generos_raw,
        })

    if not filas:
        return None, "No se encontraron filas válidas con título y puntuación en el CSV."

    promedio = round(sum(notas) / len(notas), 2)
    favoritas = [f for f in filas if f["nota"] >= 9]
    top_generos = contador_generos.most_common(5)
    anio_top = contador_anios.most_common(1)[0] if contador_anios else ("N/A", 0)
    recomendacion = recomendar_con_ia(filas, top_generos, promedio, titulos_vistos)

    return {
        "total": len(filas),
        "promedio": promedio,
        "favoritas": favoritas[:10],
        "top_generos": top_generos,
        "anio_top": anio_top,
        "titulos": filas[:25],
        "recomendacion": recomendacion,
    }, None


@app.route("/", methods=["GET", "POST"])
def index():
    resumen = None
    error = None

    if request.method == "POST":
        archivo = request.files.get("csv_file")
        if not archivo or archivo.filename == "":
            error = "Selecciona un archivo .csv antes de enviar."
        elif not archivo.filename.lower().endswith(".csv"):
            error = "El archivo debe tener extensión .csv."
        else:
            resumen, error = procesar_csv_imdb(archivo)

    return render_template("index.html", resumen=resumen, error=error)


if __name__ == "__main__":
    app.run(debug=True)
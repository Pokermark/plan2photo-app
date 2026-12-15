"""v8.28.0: retrieval over the Ask AI knowledge base (backend/knowledge/*.md) - BM25 over sections, English + Spanish queries.

search(query) -> the best sections with their heading (what the assistant cites: the screen / report / concept), the screen
keys ([tab:x] [sub:x]) so the assistant can open it, and the text. When nothing scores, it says so - the assistant then
tells the person it doesn't know instead of guessing."""
from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

KB = Path(__file__).resolve().parent.parent / "knowledge"
FILES = ("guide.md", "costcodes.md", "glossary.md", "architecture.md", "readme_features.md", "rendering_edits.md")
STOP = set("a an the and or of to in on for is are be do does how what where when which who why can i we my our it this that with "
           "from by at as me you your if then than there their them so not no yes into about should would will get got make mean means "
           "meaning use using need want please tell show "
           "como que donde cuando cual quien por para el la los las un una de del en es son se mi mis yo hago puedo con".split())
ES = {  # Spanish -> English query words (accents stripped)
    "conciliacion": "reconciliation", "concilio": "reconcile", "concilia": "reconcile", "conciliar": "reconcile", "banco": "bank", "bancario": "bank", "bancaria": "bank",
    "estado": "statement", "cuenta": "account", "importar": "import", "nomina": "payroll", "recibo": "receipt", "recibos": "receipts",
    "factura": "bill invoice", "facturas": "bills invoices", "obra": "job", "trabajo": "job work", "proyecto": "job", "presupuesto": "budget",
    "cuadrilla": "crew", "bitacora": "daily log", "diaria": "daily", "horas": "hours timesheet", "cheque": "check", "cheques": "checks",
    "cargo": "fee charge", "cargos": "fees charges", "comision": "fee", "comisiones": "fees", "interes": "interest", "intereses": "interest",
    "retencion": "retainage", "comprometido": "committed", "compromiso": "commitment", "compromisos": "commitments",
    "orden": "order", "cambio": "change", "codigo": "code", "codigos": "codes", "division": "division", "costo": "cost", "costos": "costs",
    "pago": "payment pay", "pagos": "payments", "solicitud": "application app", "proveedor": "vendor", "proveedores": "vendors",
    "subcontratista": "sub subcontractor", "subcontrato": "subcontract", "empleado": "employee", "empleados": "employees",
    "impuesto": "tax", "impuestos": "taxes", "clima": "weather", "fotos": "photos", "foto": "photo", "pendientes": "punch",
    "informe": "report", "reporte": "report", "reportes": "reports", "cierre": "close closeout", "mes": "month", "fin": "end",
    "ano": "year", "trimestre": "quarter", "aprobar": "approve", "anular": "void", "asiento": "journal entry", "libro": "ledger",
    "mayor": "general ledger", "cliente": "customer owner", "dueno": "owner", "contrato": "contract", "estimacion": "estimate",
    "presupuestos": "estimates budgets", "marcar": "clock", "entrada": "in", "salida": "out", "semana": "week", "alerta": "alert",
    "alertas": "alerts", "excedido": "over", "materiales": "material", "mano": "labor", "equipo": "equipment", "sobrefacturacion": "overbilling",
    "subfacturacion": "underbilling", "ayudante": "assistant", "asistente": "assistant", "terminar": "finish", "guardar": "save",
    "renderizado": "rendering", "render": "rendering", "borrador": "draft", "borradores": "drafts", "sombrilla": "umbrella",
    "camastros": "chaise lounges", "piscina": "pool", "alberca": "pool", "luces": "lights", "deshacer": "undo go back", "volver": "go back",
    "cambios": "changes", "anterior": "earlier previous", "reglas": "rules", "techo": "roof", "paleta": "palette", "camara": "camera", "vista": "view",
}


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))


def tokens(s: str) -> list[str]:
    out = []
    s = re.sub(r"\bset[ -]up\b", "setup", _fold(s))
    for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", s):
        if w in STOP or len(w) < 2 and not w.isdigit():
            continue
        for x in ES.get(w, w).split():
            out.append(x[:-1] if len(x) > 4 and x.endswith("s") and not x.endswith("ss") else x)
    return out


@lru_cache(maxsize=1)
def sections() -> list[dict]:
    out = []
    for fname in FILES:
        p = KB / fname
        if not p.exists():
            continue
        cur, body = None, []

        def flush():
            if cur is None:
                return
            for i in range(0, max(len(body), 1), 30):           # long generated sections are split in 30-line chunks
                text = "\n".join(body[i:i + 30]).strip()
                screens = re.findall(r"\[(tab|sub):([a-z0-9-]+)\]", cur)
                title = re.sub(r"\s*\[(tab|sub):[a-z0-9-]+\]", "", cur).strip()
                out.append({"file": fname, "title": title, "screens": [f"{k}:{v}" for k, v in screens], "text": text,
                            "tok": tokens(title) * 3 + tokens(text)})
        for line in p.read_text().splitlines():
            if line.startswith("## "):
                flush()
                cur, body = line[3:].strip(), []
            elif cur is not None:
                body.append(line)
        flush()
    return out


@lru_cache(maxsize=1)
def _idf() -> tuple[dict, float]:
    secs = sections()
    df: dict[str, int] = {}
    for s in secs:
        for t in set(s["tok"]):
            df[t] = df.get(t, 0) + 1
    n = len(secs)
    avg = sum(len(s["tok"]) for s in secs) / max(n, 1)
    return {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}, avg


def search(query: str, k: int = 4, files: tuple[str, ...] | None = None) -> dict:
    q = tokens(query)
    idf, avg = _idf()
    scored = []
    for s in sections():
        if files and s["file"] not in files:
            continue
        tf: dict[str, int] = {}
        for t in s["tok"]:
            tf[t] = tf.get(t, 0) + 1
        dl = len(s["tok"]) or 1
        sc = 0.0
        for t in set(q):
            if t in tf:
                f = tf[t]
                sc += idf.get(t, 0) * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / avg))
        if s["file"] == "guide.md":
            sc *= 1.25                                            # the hand-written guide answers "how do I" best
        elif s["file"] == "glossary.md":
            sc *= 0.6                                             # bilingual lists match many words; keep them as backup
        cover = len(set(q) & set(tf)) / max(len(set(q)), 1)
        if sc > 0:
            scored.append((sc, s, cover))
    scored.sort(key=lambda x: -x[0])
    top = [(sc, s) for sc, s, _c in scored[:k]]
    best = top[0][0] if top else 0
    cover = scored[0][2] if scored else 0
    ok = bool(top) and best >= 2.0 and (cover >= 0.6 or (cover >= 0.5 and best >= 8))
    return {"query": query, "found": ok,
            "results": [{"title": s["title"], "file": s["file"], "screens": s["screens"], "score": round(sc, 2),
                         "text": s["text"][:1800]} for sc, s in top],
            "note": None if ok else "Nothing in the Contractor Ops guide matches well - say you don't know "
                                                     "rather than guessing, and suggest who to ask."}

"""Paraguay: documento electrónico de e-Kuatia (DNIT, SIFEN). El QR del KuDE es la URL de la consulta pública
con diez parámetros (Manual Técnico SIFEN v150, sección 13.8):

    https://ekuatia.set.gov.py/consultas/qr?nVersion=150&Id=<CDC>&dFeEmiDE=<fecha en hexadecimal>
        &dRucRec=<RUC receptor sin DV> (o dNumIDRec=<documento>)&dTotGralOpe=<total>&dTotIVA=<IVA>
        &cItems=<ítems>&DigestValue=<hexadecimal>&IdCSC=<id del CSC>&cHashQR=<SHA-256>

El ambiente de pruebas usa la ruta /consultas-test/qr. El CDC (Id) tiene 44 dígitos (sección 10.1):

    tipo(2) RUC(8) DV del RUC(1) establecimiento(3) punto de expedición(3) número(7) tipo de contribuyente(1)
    fecha aaaammdd(8) tipo de emisión(1) código de seguridad(9) dígito verificador(1)

cHashQR se calcula con el código secreto del emisor (CSC), así que ClipQR no puede comprobarlo."""
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit

from clipqr.fiscal import Comprobante, invoice_result
from clipqr.fiscal.comun_latam import AVISO_INCOMPLETO, fecha_dmy
from clipqr.fiscal.ids_latam import format_ruc_py, ruc_py_dv, ruc_py_valid
from clipqr.i18n import N_, _
from clipqr.structured import format_money, register

HOSTS = ("ekuatia.set.gov.py", "www.ekuatia.set.gov.py")  # el ejemplo del manual (13.8.4.4) lleva «www.»
RUTAS = ("/consultas/qr", "/consultas-test/qr")
OBLIGATORIOS = ("nVersion", "Id", "dFeEmiDE", "dTotGralOpe", "dTotIVA", "cItems", "DigestValue", "IdCSC",
                "cHashQR")

TIPOS = {  # campo C002 (iTiDE); el 03 (importación, aún «futuro») sale como «Comprobante electrónico (tipo 03)»
    "01": N_("Factura electrónica"), "02": N_("Factura de exportación electrónica"),
    "04": N_("Autofactura electrónica"), "05": N_("Nota de crédito electrónica"),
    "06": N_("Nota de débito electrónica"), "07": N_("Nota de remisión electrónica"),
    "08": N_("Comprobante de retención electrónico"),
}


def _fecha_hex(texto):
    """dFeEmiDE: «aaaa-mm-ddThh:mm:ss» pasado a hexadecimal -> «dd/mm/aaaa», o None."""
    try:
        return fecha_dmy(bytes.fromhex(texto).decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        return None


def _numero(texto):
    """Importe de SIFEN («300000», «796412.00000000», «0E-8») -> Decimal, o None."""
    s = str(texto or "").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _texto_monto(valor):
    """Importe en otra moneda, sin los ceros de relleno: «150.50000000» -> «150.50»."""
    if valor == valor.quantize(Decimal("0.01")):
        return f"{valor:.2f}"
    return format(valor.normalize(), "f")


@register
def parse_py_sifen(text):
    s = text.strip()
    if not s.lower().startswith(("http://", "https://")):
        return None
    try:
        parts = urlsplit(s.replace("&amp;", "&"))  # la URL copiada del XML lleva los «&» escapados
    except ValueError:
        return None
    ruta = parts.path.rstrip("/").lower()
    if (parts.hostname or "").lower() not in HOSTS or ruta not in RUTAS:
        return None
    q = {k: v[0].strip() for k, v in parse_qs(parts.query, keep_blank_values=True).items()}

    avisos = []
    if ruta == "/consultas-test/qr":
        avisos.append(_("Comprobante del ambiente de pruebas: sin validez tributaria"))
    cdc = q.get("Id", "")
    if not re.fullmatch(r"\d{44}", cdc):
        return invoice_result(Comprobante("PY", "DNIT (SIFEN)", url_verificacion=s, organismo="DNIT",
                                          avisos=avisos + [_(AVISO_INCOMPLETO)]))
    tipo, ruc, estab, punto, numero = cdc[:2], cdc[2:11], cdc[11:14], cdc[14:17], cdc[17:24]
    fecha_cdc = fecha_dmy(cdc[25:33])

    incompleto = (not all(q.get(k) for k in OBLIGATORIOS)
                  or not re.fullmatch(r"[0-9a-fA-F]{64}", q.get("cHashQR", "")))
    if ruc_py_dv(cdc[:43]) != int(cdc[43]):
        avisos.append(_("El CDC no supera el dígito verificador: el QR puede estar modificado"))
    if not ruc_py_valid(ruc):
        avisos.append(_("El RUC del emisor ({ruc}) no es válido: el QR puede estar modificado",
                        ruc=format_ruc_py(ruc)))
    fecha = None
    if q.get("dFeEmiDE"):
        fecha = _fecha_hex(q["dFeEmiDE"])
        if not fecha:
            avisos.append(_("La fecha de emisión «{fecha}» no es válida", fecha=q["dFeEmiDE"]))
        elif fecha != fecha_cdc:
            incompleto = True
    if incompleto:
        avisos.insert(0, _(AVISO_INCOMPLETO))

    # TODO verificar con la especificación oficial: el total va en la moneda de la operación (campo D015), que
    # no está en el QR. Un total sin parte decimal se toma como guaraníes; con decimales no puede serlo y se muestra
    # tal cual. Los emisores escriben los importes con ocho decimales («796412.00000000», el cero como «0E-8»).
    total_txt, iva_txt = q.get("dTotGralOpe", ""), q.get("dTotIVA", "")
    total_num = _numero(total_txt)
    guaranies = total_num is not None and total_num == total_num.to_integral_value()
    total = total_num if guaranies else None
    extra = []
    if total_txt and total_num is None:
        avisos.append(_("El monto «{monto}» no es un importe válido", monto=total_txt))
    elif total_txt and not guaranies:
        extra.append((_("Monto total (moneda de la operación)"), _texto_monto(total_num)))
    if iva_txt:
        iva = _numero(iva_txt)
        if iva is None:
            avisos.append(_("El monto «{monto}» no es un importe válido", monto=iva_txt))
        else:
            extra.append((_("IVA"), format_money(iva, "PYG", "PY") if guaranies else _texto_monto(iva)))
    if cdc[33] == "2":
        extra.append((_("Emisión"), _("Contingencia")))

    receptor, receptor_label = q.get("dRucRec", ""), _("{doc} receptor", doc="RUC")
    if re.fullmatch(r"\d{1,8}", receptor):  # dRucRec va sin DV (campo D206); se calcula para mostrarlo como en el KuDE
        receptor = format_ruc_py(receptor + str(ruc_py_dv(receptor)))
    if not receptor and q.get("dNumIDRec"):
        receptor, receptor_label = q["dNumIDRec"], _("{doc} receptor", doc=_("Documento"))

    return invoice_result(Comprobante(
        "PY", "DNIT (SIFEN)",
        _(TIPOS[tipo]) if tipo in TIPOS else _("Comprobante electrónico (tipo {tipo})", tipo=tipo),
        f"{estab}-{punto}-{numero}", fecha or fecha_cdc or "", emisor=format_ruc_py(ruc),
        emisor_label=_("RUC emisor"), receptor=receptor, receptor_label=receptor_label, importe=total,
        moneda="PYG", autorizacion=cdc, autorizacion_label="CDC", url_verificacion=s, organismo="DNIT",
        extra=extra, avisos=avisos))

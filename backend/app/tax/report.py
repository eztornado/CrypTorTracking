"""Render the tax report to PDF, mirroring CoinTracking's layout."""
from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .service import TaxReport, _eur

INCOME_LABELS_ES = {
    "airdrops": "Suma de airdrops",
    "mineria_no_comercial": "Suma de minería (no comercial)",
    "prestamos": "Suma de préstamos",
    "dividendos": "Suma de dividendos",
    "otros_ingresos": "Suma de otros ingresos",
    "intereses": "Suma de intereses",
    "recompensas_bonus": "Suma de recompensas/bonus",
    "masternodes": "Suma de masternodes",
    "recompensas_liquidez": "Suma de recompensas de liquidez",
    "recompensas_staking": "Suma de recompensas de staking",
}


def _money(value: float) -> str:
    return f"{value:,.2f} EUR".replace(",", "·").replace(".", ",").replace("·", ".")


def render_report_pdf(report: TaxReport, holdings: list[dict] | None = None,
                      lineage: dict | None = None,
                      wallets: list[dict] | None = None) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
        title=f"Informe fiscal {report.year}",
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=15, spaceAfter=10)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=10)
    normal = styles["BodyText"]
    story = []

    if report.year:
        story.append(Paragraph(f"Informe fiscal para el ejercicio {report.year}", h1))
        period = (f"Incluye las transacciones del 01.01.{report.year} al "
                  f"31.12.{report.year}. ")
    else:
        story.append(Paragraph("Informe fiscal — todos los ejercicios", h1))
        period = "Incluye todas las transacciones registradas en el alcance. "
    story.append(Paragraph(period + "Método de cálculo: FIFO global por activo.", normal))
    story.append(Spacer(1, 8))

    # --- I. Resumen --------------------------------------------------------- #
    story.append(Paragraph("I. Resumen", h2))

    story.append(Paragraph("1. Ganancias/pérdidas de capital (operaciones al contado)", normal))
    cap = [
        ["Precio de venta", _money(_eur(report.spot.proceeds_eur))],
        ["Costes de adquisición", _money(_eur(report.spot.cost_eur))],
        ["Ganancias/pérdidas de capital:", _money(_eur(report.spot.gain_eur))],
    ]
    story.append(_kv_table(cap, bold_last=True))

    if report.gifts_sent.proceeds_eur or report.gifts_sent.cost_eur:
        story.append(Paragraph("1.2. Regalos enviados", normal))
        story.append(_kv_table([
            ["Precio de venta", _money(_eur(report.gifts_sent.proceeds_eur))],
            ["Costes de adquisición", _money(_eur(report.gifts_sent.cost_eur))],
            ["Ganancias/pérdidas de capital:", _money(_eur(report.gifts_sent.gain_eur))],
        ], bold_last=True))

    story.append(Spacer(1, 4))
    story.append(_kv_table([
        ["Ganancias/pérdidas de capital totales (IRPF, base del ahorro):",
         _money(_eur(report.capital_gains_total))],
    ], bold_last=True, box=True))

    if report.incomplete_disposals:
        story.append(Paragraph(
            "1.3. Operaciones pendientes de valorar (NO incluidas en el total)",
            normal,
        ))
        story.append(_kv_table([
            ["Operaciones incompletas", str(len(report.incomplete_disposals))],
            ["Precio de venta (estimación provisional)",
             _money(_eur(report.complete_proceeds_eur + report.provisional.proceeds_eur))],
            ["Coste de adquisición (estimación provisional)",
             _money(_eur(report.complete_cost_eur + report.provisional.cost_eur))],
            ["Resultado (estimación provisional)",
             _money(_eur(report.capital_gains_provisional))],
        ], bold_last=True))

    # --- 2. Ingresos generales --------------------------------------------- #
    story.append(Paragraph("2. Ingresos generales", h2))
    income_rows = [
        [INCOME_LABELS_ES.get(k, k), _money(v)]
        for k, v in sorted(report.income_taxable.items())
    ]
    income_rows.append(["Suma de ingresos generales:",
                        _money(_eur(report.income_taxable_total))])
    story.append(_kv_table(income_rows, bold_last=True))

    if report.income_nontaxable:
        story.append(Paragraph("3. Ingresos no imponibles", h2))
        story.append(_kv_table([
            ["Suma de ingresos no imponibles:", _money(_eur(report.income_nontaxable))],
        ], bold_last=True))

    # --- II. Transacciones por activo -------------------------------------- #
    story.append(Spacer(1, 10))
    story.append(Paragraph("II. Transacciones — Ganancias/pérdidas por activo", h2))
    if report.hidden_dust:
        story.append(Paragraph(
            f"(Se omiten {report.hidden_dust} activos spam/dust con valor 0 € para "
            "mayor legibilidad; no afectan a los totales.)", normal))
    for d in report.details:
        story.append(Spacer(1, 6))
        story.append(Paragraph(f"Activo: {d.symbol}", normal))
        data = [["Cantidad", "F. adquisición", "Wallet origen", "F. venta", "Base coste",
                 "Ingresos", "Bº/Pª"]]
        for r in d.rows:
            gain = _money(_eur(r.gain_eur)) + (" *" if r.needs_price else "")
            data.append([
                f"{r.quantity:.6f}".rstrip("0").rstrip("."),
                r.acquired_at.strftime("%d.%m.%Y") if r.acquired_at else "—",
                (r.buy_wallet or r.buy_source or "—"),
                r.sold_at.strftime("%d.%m.%Y"),
                _money(_eur(r.cost_basis_eur)),
                _money(_eur(r.proceeds_eur)),
                gain,
            ])
        data.append(["", "", "", "Suma:", _money(_eur(d.cost_eur)),
                     _money(_eur(d.proceeds_eur)), _money(_eur(d.gain_eur))])
        story.append(_detail_table(data))

    if any(r.needs_price for d in report.details for r in d.rows):
        story.append(Paragraph(
            "* Operación incompleta: falta el precio de venta o el coste de "
            "adquisición. Se muestra en el detalle pero no suma en los totales.",
            normal,
        ))

    if holdings:
        story.append(Spacer(1, 12))
        story.append(Paragraph("III. Balances (tenencias y coste base)", h2))
        bdata = [["Activo", "Cantidad", "Coste medio", "Coste base"]]
        for h in holdings:
            bdata.append([
                h["activo"], f'{h["cantidad"]:.6f}'.rstrip("0").rstrip("."),
                _money(h["coste_medio_eur"]), _money(h["coste_base_eur"]),
            ])
        story.append(_detail_table(bdata))

    # --- Guía para la declaración de la renta --------------------------------- #
    from .service import declaration_guide
    guide = declaration_guide(report)
    gp = guide["ganancias_patrimoniales"]
    story.append(Spacer(1, 12))
    story.append(Paragraph("Guía para la declaración de la renta (IRPF)", h2))
    story.append(_kv_table([
        ["Ganancias/pérdidas al contado", _money(gp["al_contado"])],
        ["Ganancias/pérdidas en regalos enviados", _money(gp["regalos_enviados"])],
        ["Ganancias/pérdidas en NFTs", _money(gp["nfts"])],
        ["Ganancias/pérdidas en márgenes/derivados/futuros", _money(gp["margenes_derivados_futuros"])],
        ["TOTAL a integrar en la base imponible del ahorro", _money(gp["total_base_ahorro"])],
    ], bold_last=True, box=True))

    story.append(Spacer(1, 6))
    story.append(Paragraph("Resumen agrupado por activo (para volcar en la declaración)", normal))
    gdata = [["Activo", "Cant.", "1ª compra", "Últ. venta", "P.m. compra",
              "P.m. venta", "Coste", "Ingresos", "Resultado"]]
    for a in guide["resumen_por_activo"]:
        gdata.append([
            a["activo"], f'{a["cantidad"]:.4f}'.rstrip("0").rstrip("."),
            a["primera_compra"] or "—", a["ultima_venta"] or "—",
            _money(a["precio_medio_compra_eur"]), _money(a["precio_medio_venta_eur"]),
            _money(a["coste_total_eur"]), _money(a["ingresos_total_eur"]),
            _money(a["resultado_eur"]),
        ])
    gt = Table(gdata, repeatRows=1)
    gt.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.whitesmoke]),
        ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    story.append(gt)
    cuadre = "✓ cuadrado con el total" if guide["cuadre_ok"] else "⚠ revisar cuadre"
    story.append(Paragraph(f"<i>La suma de resultados por activo {cuadre}.</i>", normal))
    story.append(Spacer(1, 4))
    story.append(Paragraph(guide["casillas_ayuda"], normal))

    if report.warnings:
        story.append(Spacer(1, 10))
        for w in report.warnings:
            story.append(Paragraph(f"⚠ {w}", normal))

    if lineage is not None:
        story.append(Spacer(1, 12))
        story.extend(_lineage_flowables(
            lineage, styles, "IV. Lineaje de permutas — origen de los fondos"))

    if wallets:
        story.append(Spacer(1, 12))
        story.append(Paragraph("Leyenda de wallets", h2))
        wdata = [["Nombre", "Red", "Dirección"]]
        for w in wallets:
            wdata.append([
                w["nombre"], w["red"],
                Paragraph(f'<font face="Courier" size="6">{w["direccion"]}</font>',
                          styles["BodyText"]),
            ])
        wt = Table(wdata, repeatRows=1, colWidths=[40 * mm, 18 * mm, 116 * mm])
        wt.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        story.append(wt)

    doc.build(story)
    return buf.getvalue()


def _num2(value: float) -> str:
    """Plain amount with Spanish thousands/decimal separators (no currency suffix)."""
    return f"{value:,.2f}".replace(",", "·").replace(".", ",").replace("·", ".")


def _qty(value: float) -> str:
    return f"{value:.8f}".rstrip("0").rstrip(".")


# CoinTracking-style disposal columns (section 1.1.1 of the reference report).
_LINEAGE_COLS = [
    "Cantidad", "F. adquisición", "F. venta", "Compra/Entrada el",
    "Moneda", "Categoría", "Tipo", "Base coste", "Ingresos", "Bº/Pª",
]
_LINEAGE_WIDTHS = [24, 17, 17, 21, 14, 20, 15, 16, 16, 16]  # mm, ~176 total


def _lineage_flowables(lineage: dict, styles, heading: str) -> list:
    """Permuta provenance as CoinTracking's per-asset disposal tables: every FIFO
    disposal feeding the wallet, grouped by asset, with a per-asset subtotal."""
    h2 = ParagraphStyle("lh", parent=styles["Heading2"], fontSize=12, spaceBefore=10)
    asset_h = ParagraphStyle("la", parent=styles["BodyText"], fontSize=8,
                             fontName="Helvetica-Bold", spaceBefore=8, spaceAfter=2)
    cell = ParagraphStyle("lc", parent=styles["BodyText"], fontSize=6, leading=7)

    grupos = lineage.get("disposiciones_por_activo")
    out = [Paragraph(heading, h2)]

    if not grupos:  # fallback: nothing traced
        out.append(Paragraph(
            f"{lineage.get('num_permutas', 0)} permutas relacionadas. Sin "
            "disposiciones con coste trazable para mostrar.", styles["BodyText"]))
        return out

    n = sum(len(g["filas"]) for g in grupos)
    out.append(Paragraph(
        f"{n} disposiciones trazadas por FIFO desde las ventas liquidadas hacia "
        "atrás, hasta el origen real de los fondos. Categoría de transacción: "
        "Cripto → Cripto (permutas) y Cripto → Fiat (venta final).", styles["BodyText"]))
    out.append(Spacer(1, 4))

    for g in grupos:
        s = g["suma"]
        out.append(Paragraph(f"Activo: {g['activo']}", asset_h))
        data = [_LINEAGE_COLS]
        for f in g["filas"]:
            data.append([
                _qty(f["cantidad"]),
                f["fecha_adquisicion"][:10] if f["fecha_adquisicion"] else "—",
                f["fecha_venta"][:10],
                Paragraph(f["compra_entrada"] or "—", cell),
                f["moneda_compra"] or "—",
                f["categoria"],
                f["tipo"],
                _num2(f["base_coste_eur"]),
                _num2(f["ingresos_eur"]),
                _num2(f["beneficio_eur"]),
            ])
        data.append([
            "", "", "", "", "", "", "Suma:",
            _num2(s["base_coste_eur"]), _num2(s["ingresos_eur"]), _num2(s["beneficio_eur"]),
        ])
        t = Table(data, repeatRows=1, colWidths=[w * mm for w in _LINEAGE_WIDTHS])
        t.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 6),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("ALIGN", (0, 0), (0, -1), "RIGHT"),
            ("ALIGN", (7, 0), (-1, -1), "RIGHT"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
            ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.grey),
            ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.whitesmoke]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        out.append(t)
    return out


def render_lineage_pdf(lineage: dict) -> bytes:
    """Standalone chronological provenance PDF."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title="Lineaje de permutas")
    styles = getSampleStyleSheet()
    doc.build(_lineage_flowables(lineage, styles, "Lineaje FIFO de permutas — origen de los fondos"))
    return buf.getvalue()


def _kv_table(rows, *, bold_last=False, box=False) -> Table:
    t = Table(rows, colWidths=[120 * mm, 50 * mm])
    style = [
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]
    if bold_last:
        style.append(("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"))
    if box:
        style.append(("BOX", (0, 0), (-1, -1), 0.5, colors.grey))
        style.append(("BACKGROUND", (0, 0), (-1, -1), colors.whitesmoke))
    t.setStyle(TableStyle(style))
    return t


def _detail_table(data) -> Table:
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
        ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.grey),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    return t

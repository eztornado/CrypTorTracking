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
            data.append([
                f"{r.quantity:.6f}".rstrip("0").rstrip("."),
                r.acquired_at.strftime("%d.%m.%Y") if r.acquired_at else "—",
                (r.buy_wallet or r.buy_source or "—"),
                r.sold_at.strftime("%d.%m.%Y"),
                _money(_eur(r.cost_basis_eur)),
                _money(_eur(r.proceeds_eur)),
                _money(_eur(r.gain_eur)),
            ])
        data.append(["", "", "", "Suma:", _money(_eur(d.cost_eur)),
                     _money(_eur(d.proceeds_eur)), _money(_eur(d.gain_eur))])
        story.append(_detail_table(data))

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


def _lineage_flowables(lineage: dict, styles, heading: str) -> list:
    """Flowables for the permuta-provenance section (chronological: origin first)."""
    h2 = ParagraphStyle("lh", parent=styles["Heading2"], fontSize=12, spaceBefore=10)
    out = [
        Paragraph(heading, h2),
        Paragraph(
            f"{lineage['num_permutas']} permutas relacionadas, en orden cronológico "
            "(origen en depósito/fiat → conversión final). Trazado por FIFO desde las "
            "ventas liquidadas hacia atrás, a través de stablecoins hasta el origen real.",
            styles["BodyText"]),
        Spacer(1, 6),
    ]

    def _legs(legs):
        return "<br/>".join(
            f"{l['cantidad']:.4f}".rstrip("0").rstrip(".") + f" {l['activo']}"
            + (f" ({l['valor_eur']:.2f}€)" if l.get("valor_eur") is not None else " (s/p)")
            for l in legs
        ) or "—"

    data = [["Fecha", "Origen", "Wallet", "Sale", "Entra"]]
    for p in lineage["permutas"]:
        data.append([
            p["fecha"][:10], p["origen"], (p["wallet"] or ""),
            Paragraph(_legs(p["salidas"]), styles["BodyText"]),
            Paragraph(_legs(p["entradas"]), styles["BodyText"]),
        ])
    t = Table(data, repeatRows=1, colWidths=[20 * mm, 16 * mm, 24 * mm, 60 * mm, 60 * mm])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.whitesmoke]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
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

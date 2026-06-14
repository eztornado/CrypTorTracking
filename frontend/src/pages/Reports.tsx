import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { eur, num, shortDate, YEARS } from "../lib";

export default function Reports() {
  const qc = useQueryClient();
  const [year, setYear] = useState(2025);
  const report = useQuery({ queryKey: ["report", year], queryFn: () => api.report(year) });
  const [msg, setMsg] = useState<string | null>(null);
  const [showResidency, setShowResidency] = useState(false);
  const residency = useQuery({
    queryKey: ["report-residency"],
    queryFn: api.reportResidency,
    enabled: showResidency,
  });
  const [showScoped, setShowScoped] = useState(false);
  const [mode, setMode] = useState<"isolated" | "traced">("traced");
  const scoped = useQuery({
    queryKey: ["report-scoped", "binance", mode],
    queryFn: () => api.reportScoped("binance", undefined, mode),
    enabled: showScoped,
  });

  const resolve = useMutation({
    mutationFn: api.resolvePrices,
    onSuccess: (r) => {
      setMsg(`Resueltos ${r.resolved} precios; ${r.failed} sin valorar.`);
      qc.invalidateQueries({ queryKey: ["report"] });
      setTimeout(() => setMsg(null), 5000);
    },
  });

  const d = report.data;
  const cap = d?.resumen.ganancias_capital;
  const income = Object.entries(d?.resumen.ingresos_generales ?? {}).filter(([k]) => k !== "total");

  return (
    <div>
      <h1>Informe fiscal</h1>
      <p className="subtitle">Cálculo FIFO global por activo. Estructura compatible con la declaración española.</p>

      <div className="card">
        <div className="row">
          <select value={year} onChange={(e) => setYear(Number(e.target.value))}>
            {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          <button className="btn secondary" disabled={resolve.isPending} onClick={() => resolve.mutate()}>
            {resolve.isPending ? "Resolviendo…" : "Resolver precios"}
          </button>
          <a className="btn" href={api.reportPdfUrl(year)} target="_blank" rel="noreferrer">Descargar PDF</a>
        </div>
      </div>

      <div className="card" style={{ borderColor: "var(--accent)" }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <strong>★ Informe de residencia (justificación Binance)</strong>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              Solo las ventas liquidadas en Binance (lo que debes justificar como
              ingreso), con el coste rastreado a sus adquisiciones reales. Excluye
              los trades on-chain no relacionados.
            </div>
          </div>
          <button className="btn" onClick={() => setShowResidency((v) => !v)}>
            {showResidency ? "Ocultar" : "Generar"}
          </button>
        </div>
        {showResidency && residency.isLoading && <p className="muted" style={{ marginTop: 12 }}>Calculando FIFO completo… (puede tardar)</p>}
        {showResidency && residency.data && (
          <div style={{ marginTop: 12 }}>
            <div className="cards">
              <div className="card stat">
                <div className="label">Resultado (base del ahorro)</div>
                <div className="value" style={{ color: residency.data.resumen.ganancias_capital.total >= 0 ? "var(--green)" : "var(--red)" }}>
                  {eur(residency.data.resumen.ganancias_capital.total)}
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>corte: {residency.data.corte_residencia?.slice(0, 10)}</div>
              </div>
              <div className="card stat">
                <div className="label">Precio de venta</div>
                <div className="value">{eur(residency.data.resumen.ganancias_capital.al_contado.precio_venta)}</div>
              </div>
              <div className="card stat">
                <div className="label">Coste de adquisición</div>
                <div className="value">{eur(residency.data.resumen.ganancias_capital.al_contado.coste_adquisicion)}</div>
              </div>
            </div>
            {residency.data.filas_sin_precio > 0 && (
              <div className="warn">⚠ {residency.data.filas_sin_precio} disposiciones sin precio (memecoins sin fuente). El resto está valorado.</div>
            )}
            <div className="row">
              <a className="btn" href={api.reportResidencyPdfUrl()} target="_blank" rel="noreferrer">Descargar PDF (resumen Binance)</a>
              <a className="btn secondary" href={api.reportLineagePdfUrl()} target="_blank" rel="noreferrer">Descargar lineaje de permutas</a>
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <strong>Informe acotado a Binance (solo conversiones a EUR)</strong>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              FIFO solo sobre los movimientos del informe de Binance. Depósitos crypto
              valorados a precio de mercado histórico en su fecha.
            </div>
          </div>
          <div className="row">
            <select value={mode} onChange={(e) => setMode(e.target.value as "isolated" | "traced")}>
              <option value="traced">Trazado (coste real de compra)</option>
              <option value="isolated">Aislado (valor al depositar)</option>
            </select>
            <button className="btn secondary" onClick={() => setShowScoped((v) => !v)}>
              {showScoped ? "Ocultar" : "Generar"}
            </button>
          </div>
        </div>
        {showScoped && scoped.isLoading && <p className="muted" style={{ marginTop: 12 }}>Calculando FIFO…</p>}
        {showScoped && scoped.data && (
          <div style={{ marginTop: 12 }}>
            <div className="cards">
              <div className="card stat">
                <div className="label">Ganancia/pérdida (Binance)</div>
                <div className="value" style={{ color: scoped.data.resumen.ganancias_capital.total >= 0 ? "var(--green)" : "var(--red)" }}>
                  {eur(scoped.data.resumen.ganancias_capital.total)}
                </div>
              </div>
              <div className="card stat">
                <div className="label">Precio de venta</div>
                <div className="value">{eur(scoped.data.resumen.ganancias_capital.al_contado.precio_venta)}</div>
              </div>
              <div className="card stat">
                <div className="label">Coste de adquisición</div>
                <div className="value">{eur(scoped.data.resumen.ganancias_capital.al_contado.coste_adquisicion)}</div>
              </div>
            </div>
            {(scoped.data.adquisiciones_sin_precio?.length ?? 0) > 0 && (
              <div className="card" style={{ background: "rgba(210,153,34,0.08)" }}>
                <strong>⚠ Operaciones a completar ({scoped.data.adquisiciones_sin_precio!.length})</strong>
                <div className="muted" style={{ fontSize: 12, margin: "4px 0 8px" }}>
                  Adquisiciones que alimentan estas ventas y no tienen precio. Pulsa “Resolver precios” o valóralas en Transacciones.
                </div>
                <table>
                  <thead><tr><th>Activo</th><th className="num">Cantidad</th><th>Fecha</th><th>Origen</th><th>Wallet</th></tr></thead>
                  <tbody>
                    {scoped.data.adquisiciones_sin_precio!.slice(0, 30).map((u) => (
                      <tr key={u.movimiento_id}>
                        <td>{u.activo}</td><td className="num mono">{u.cantidad}</td>
                        <td className="muted">{u.fecha}</td><td><span className="pill">{u.origen}</span></td>
                        <td className="muted">{u.wallet}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {(scoped.data.disposiciones_sin_adquisicion?.length ?? 0) > 0 && (
              <div className="warn">
                Ventas sin adquisición trazable (coste 0):{" "}
                {scoped.data.disposiciones_sin_adquisicion!.map((u) => `${u.cantidad_sin_origen} ${u.activo}`).join(", ")}
              </div>
            )}
            <a className="btn" href={api.reportScopedPdfUrl("binance", undefined, mode)} target="_blank" rel="noreferrer">
              Descargar PDF (Binance)
            </a>
          </div>
        )}
      </div>

      {d?.filas_sin_precio ? (
        <div className="warn">
          ⚠ {d.filas_sin_precio} disposiciones sin precio EUR. Pulsa “Resolver precios” o
          corrígelas en Transacciones para un informe exacto.
        </div>
      ) : null}

      {cap && (
        <div className="cards">
          <div className="card stat">
            <div className="label">Ganancia/pérdida de capital</div>
            <div className="value" style={{ color: cap.total >= 0 ? "var(--green)" : "var(--red)" }}>{eur(cap.total)}</div>
            <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>{cap.nota}</div>
          </div>
          <div className="card stat">
            <div className="label">Precio de venta</div>
            <div className="value">{eur(cap.al_contado.precio_venta)}</div>
          </div>
          <div className="card stat">
            <div className="label">Coste de adquisición</div>
            <div className="value">{eur(cap.al_contado.coste_adquisicion)}</div>
          </div>
          <div className="card stat">
            <div className="label">Ingresos generales</div>
            <div className="value">{eur(d?.resumen.ingresos_generales.total ?? 0)}</div>
          </div>
        </div>
      )}

      {income.length > 0 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Ingresos generales</h2>
          <table>
            <tbody>
              {income.map(([k, v]) => (
                <tr key={k}><td>{k.replace(/_/g, " ")}</td><td className="num">{eur(v)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2>Detalle por activo</h2>
      {(d?.detalle_por_activo ?? []).map((a) => (
        <div className="card" key={a.fifo_key} style={{ padding: 0 }}>
          <div className="row" style={{ padding: "12px 16px", justifyContent: "space-between" }}>
            <strong>{a.activo}</strong>
            <span className={a.ganancia_eur >= 0 ? "pos" : "neg"}>{eur(a.ganancia_eur)}</span>
          </div>
          <table>
            <thead>
              <tr>
                <th className="num">Cantidad</th><th>Adquisición</th><th>Venta</th>
                <th className="num">Base coste</th><th className="num">Ingresos</th><th className="num">Beneficio</th>
              </tr>
            </thead>
            <tbody>
              {a.operaciones.map((r, i) => (
                <tr key={i}>
                  <td className="num mono">{num(r.cantidad)}</td>
                  <td className="muted">{r.fecha_adquisicion ? shortDate(r.fecha_adquisicion) : "—"}</td>
                  <td className="muted">{shortDate(r.fecha_venta)}</td>
                  <td className="num">{eur(r.base_coste_eur)}</td>
                  <td className="num">{eur(r.ingresos_eur)}</td>
                  <td className={`num ${r.beneficio_eur >= 0 ? "pos" : "neg"}`}>
                    {eur(r.beneficio_eur)}{r.sin_precio && <span className="tag-need"> *</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
      {d?.detalle_por_activo.length === 0 && <div className="empty">Sin disposiciones en {year}.</div>}

      {msg && <div className="toast">{msg}</div>}
    </div>
  );
}

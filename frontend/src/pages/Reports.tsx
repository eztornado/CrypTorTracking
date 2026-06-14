import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { eur, num, shortDate, YEARS } from "../lib";

export default function Reports() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<"annual" | "wallet">("annual");
  const [msg, setMsg] = useState<string | null>(null);

  const resolve = useMutation({
    mutationFn: api.resolvePrices,
    onSuccess: (r) => {
      setMsg(`Resueltos ${r.resolved} precios; ${r.failed} sin valorar.`);
      qc.invalidateQueries({ queryKey: ["report"] });
      setTimeout(() => setMsg(null), 5000);
    },
  });

  return (
    <div>
      <h1>Informe fiscal</h1>
      <p className="subtitle">FIFO global por activo · estructura compatible con la declaración española.</p>

      <div className="row" style={{ marginBottom: 16 }}>
        <button className={`btn ${tab === "annual" ? "" : "secondary"}`} onClick={() => setTab("annual")}>
          Anual IRPF (todas las cuentas)
        </button>
        <button className={`btn ${tab === "wallet" ? "" : "secondary"}`} onClick={() => setTab("wallet")}>
          Por origen (una wallet)
        </button>
        <button className="btn secondary" style={{ marginLeft: "auto" }} disabled={resolve.isPending} onClick={() => resolve.mutate()}>
          {resolve.isPending ? "Resolviendo precios…" : "Resolver precios"}
        </button>
      </div>

      {tab === "annual" ? <AnnualReport /> : <WalletReport />}

      {msg && <div className="toast">{msg}</div>}
    </div>
  );
}

function YearSelect({ year, onChange }: { year: number; onChange: (y: number) => void }) {
  return (
    <select value={year} onChange={(e) => onChange(Number(e.target.value))}>
      {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
    </select>
  );
}

// ---- Type A: annual report, all accounts ---- //
function AnnualReport() {
  const [year, setYear] = useState(2025);
  const report = useQuery({ queryKey: ["report", year], queryFn: () => api.report(year) });
  const d = report.data;
  const cap = d?.resumen.ganancias_capital;
  const income = Object.entries(d?.resumen.ingresos_generales ?? {}).filter(([k]) => k !== "total");

  return (
    <div>
      <div className="card">
        <div className="row">
          <label className="muted">Ejercicio</label>
          <YearSelect year={year} onChange={setYear} />
          <a className="btn" href={api.reportPdfUrl(year)} target="_blank" rel="noreferrer">Descargar PDF</a>
        </div>
      </div>

      {d?.filas_sin_precio ? (
        <div className="warn">⚠ {d.filas_sin_precio} disposiciones sin precio EUR. Pulsa “Resolver precios” para un informe exacto.</div>
      ) : null}

      {cap && <Totals cap={cap} income={d?.resumen.ingresos_generales.total ?? 0} />}

      {income.length > 0 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Ingresos generales</h2>
          <table><tbody>
            {income.map(([k, v]) => (<tr key={k}><td>{k.replace(/_/g, " ")}</td><td className="num">{eur(v)}</td></tr>))}
          </tbody></table>
        </div>
      )}

      <h2>Detalle por activo</h2>
      <AssetDetail rows={d?.detalle_por_activo ?? []} emptyLabel={`Sin disposiciones en ${year}.`} />

      {d?.guia_renta && <Guide guide={d.guia_renta} />}
    </div>
  );
}

// ---- Type B: per-wallet traced report + lineage ---- //
function WalletReport() {
  const wallets = useQuery({ queryKey: ["wallets"], queryFn: api.listWallets });
  const [walletId, setWalletId] = useState<number | null>(null);
  const [year, setYear] = useState(2025);
  const wid = walletId ?? wallets.data?.[0]?.id ?? null;

  const report = useQuery({
    queryKey: ["report-wallet", wid, year],
    queryFn: () => api.reportByWallet(wid!, year),
    enabled: wid != null,
  });
  const d = report.data;
  const cap = d?.resumen.ganancias_capital;

  return (
    <div>
      <div className="card">
        <div className="row">
          <label className="muted">Wallet origen</label>
          <select value={wid ?? ""} onChange={(e) => setWalletId(Number(e.target.value))}>
            {(wallets.data ?? []).map((w) => (
              <option key={w.id} value={w.id}>{w.label} ({w.chain})</option>
            ))}
          </select>
          <label className="muted">Ejercicio</label>
          <YearSelect year={year} onChange={setYear} />
          {wid != null && (
            <div className="row" style={{ marginLeft: "auto" }}>
              <a className="btn" href={api.reportByWalletPdfUrl(wid, year)} target="_blank" rel="noreferrer">PDF completo (fiscal + lineaje)</a>
              <a className="btn secondary" href={api.reportByWalletLineagePdfUrl(wid, year)} target="_blank" rel="noreferrer">Solo lineaje</a>
            </div>
          )}
        </div>
        <p className="muted" style={{ fontSize: 12, margin: "10px 2px 0" }}>
          FIFO de las ventas liquidadas en esta wallet durante el ejercicio, con el coste
          rastreado recursivamente a sus permutas de origen. Excluye trades no relacionados.
        </p>
      </div>

      {report.isLoading && <p className="muted">Calculando FIFO…</p>}
      {cap && <Totals cap={cap} income={d?.resumen.ingresos_generales.total ?? 0} />}

      {(d?.adquisiciones_sin_precio?.length ?? 0) > 0 && (
        <div className="card" style={{ background: "rgba(210,153,34,0.08)" }}>
          <strong>⚠ Operaciones a completar ({d!.adquisiciones_sin_precio!.length})</strong>
          <div className="muted" style={{ fontSize: 12, margin: "4px 0 8px" }}>
            Adquisiciones que alimentan estas ventas y aún no tienen precio.
          </div>
          <table>
            <thead><tr><th>Activo</th><th className="num">Cantidad</th><th>Fecha</th><th>Wallet</th></tr></thead>
            <tbody>
              {d!.adquisiciones_sin_precio!.slice(0, 30).map((u) => (
                <tr key={u.movimiento_id}>
                  <td>{u.activo}</td><td className="num mono">{u.cantidad}</td>
                  <td className="muted">{u.fecha}</td><td className="muted">{u.wallet}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2>Detalle por activo</h2>
      <AssetDetail rows={d?.detalle_por_activo ?? []} emptyLabel="Sin ventas en esta wallet/ejercicio." />

      {d?.guia_renta && <Guide guide={d.guia_renta} />}
    </div>
  );
}

function Guide({ guide }: { guide: NonNullable<import("../api").Report["guia_renta"]> }) {
  const gp = guide.ganancias_patrimoniales;
  return (
    <div className="card" style={{ borderColor: "var(--accent)" }}>
      <h2 style={{ marginTop: 0 }}>Guía para la declaración de la renta (IRPF)</h2>
      <table style={{ maxWidth: 520 }}>
        <tbody>
          <tr><td>Ganancias/pérdidas al contado</td><td className="num">{eur(gp.al_contado)}</td></tr>
          <tr><td>Regalos enviados</td><td className="num">{eur(gp.regalos_enviados)}</td></tr>
          <tr><td>NFTs</td><td className="num">{eur(gp.nfts)}</td></tr>
          <tr><td>Márgenes/derivados/futuros</td><td className="num">{eur(gp.margenes_derivados_futuros)}</td></tr>
          <tr><td><strong>TOTAL (base imponible del ahorro)</strong></td>
            <td className="num"><strong style={{ color: gp.total_base_ahorro >= 0 ? "var(--green)" : "var(--red)" }}>{eur(gp.total_base_ahorro)}</strong></td></tr>
        </tbody>
      </table>

      <h2 style={{ fontSize: 14 }}>Resumen agrupado por activo {guide.cuadre_ok ? "✓" : "⚠"}</h2>
      <table>
        <thead><tr>
          <th>Activo</th><th className="num">Cantidad</th><th>1ª compra</th><th>Últ. venta</th>
          <th className="num">P.m. compra</th><th className="num">P.m. venta</th><th className="num">Resultado</th>
        </tr></thead>
        <tbody>
          {guide.resumen_por_activo.map((a) => (
            <tr key={a.activo}>
              <td><strong>{a.activo}</strong></td>
              <td className="num mono">{num(a.cantidad)}</td>
              <td className="muted">{a.primera_compra ?? "—"}</td>
              <td className="muted">{a.ultima_venta ?? "—"}</td>
              <td className="num">{eur(a.precio_medio_compra_eur)}</td>
              <td className="num">{eur(a.precio_medio_venta_eur)}</td>
              <td className={`num ${a.resultado_eur >= 0 ? "pos" : "neg"}`}>{eur(a.resultado_eur)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>{guide.casillas_ayuda}</p>
    </div>
  );
}

function Totals({ cap, income }: { cap: any; income: number }) {
  return (
    <div className="cards">
      <div className="card stat">
        <div className="label">Ganancia/pérdida de capital</div>
        <div className="value" style={{ color: cap.total >= 0 ? "var(--green)" : "var(--red)" }}>{eur(cap.total)}</div>
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>{cap.nota}</div>
      </div>
      <div className="card stat"><div className="label">Precio de venta</div><div className="value">{eur(cap.al_contado.precio_venta)}</div></div>
      <div className="card stat"><div className="label">Coste de adquisición</div><div className="value">{eur(cap.al_contado.coste_adquisicion)}</div></div>
      <div className="card stat"><div className="label">Ingresos generales</div><div className="value">{eur(income)}</div></div>
    </div>
  );
}

function AssetDetail({ rows, emptyLabel }: { rows: any[]; emptyLabel: string }) {
  if (rows.length === 0) return <div className="empty">{emptyLabel}</div>;
  return (
    <>
      {rows.map((a) => (
        <div className="card" key={a.fifo_key} style={{ padding: 0 }}>
          <div className="row" style={{ padding: "12px 16px", justifyContent: "space-between" }}>
            <strong>{a.activo}</strong>
            <span className={a.ganancia_eur >= 0 ? "pos" : "neg"}>{eur(a.ganancia_eur)}</span>
          </div>
          <table>
            <thead><tr>
              <th className="num">Cantidad</th><th>Adquisición</th><th>Wallet</th><th>Venta</th>
              <th className="num">Base coste</th><th className="num">Ingresos</th><th className="num">Beneficio</th>
            </tr></thead>
            <tbody>
              {a.operaciones.map((r: any, i: number) => (
                <tr key={i}>
                  <td className="num mono">{num(r.cantidad)}</td>
                  <td className="muted">{r.fecha_adquisicion ? shortDate(r.fecha_adquisicion) : "—"}</td>
                  <td className="muted">{r.wallet_compra ?? r.origen_compra}</td>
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
    </>
  );
}

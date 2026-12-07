import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { eur, num, YEARS } from "../lib";

export default function Balances() {
  const [year, setYear] = useState(2025);
  const bal = useQuery({ queryKey: ["balances", year], queryFn: () => api.balances(year) });

  return (
    <div>
      <h1>Balances por año</h1>
      <p className="subtitle">Tenencias y coste base a 31 de diciembre, según los lotes FIFO abiertos.</p>

      <div className="card">
        <div className="row">
          <label className="muted">Ejercicio</label>
          <select value={year} onChange={(e) => setYear(Number(e.target.value))}>
            {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          <div style={{ marginLeft: "auto" }} className="muted">
            {bal.data?.num_activos ?? 0} activos · coste base total{" "}
            <strong style={{ color: "var(--text)" }}>{eur(bal.data?.total_coste_base_eur ?? 0)}</strong>
          </div>
        </div>
      </div>

      {(bal.data?.warnings?.length ?? 0) > 0 && (
        <div className="warn">
          {bal.data!.warnings.slice(0, 8).map((w, i) => <div key={i}>⚠ {w}</div>)}
          {bal.data!.warnings.length > 8 && <div>… y {bal.data!.warnings.length - 8} avisos más.</div>}
        </div>
      )}

      <div className="card" style={{ padding: 0 }}>
        <table>
          <thead>
            <tr>
              <th>Activo</th><th className="num">Cantidad</th>
              <th className="num">Coste medio</th><th className="num">Coste base (EUR)</th>
              <th className="num">Coste cubierto</th>
            </tr>
          </thead>
          <tbody>
            {(bal.data?.holdings ?? []).map((h) => {
              const coverage = h.cobertura_coste ?? h.cobertura_precio ?? 0;
              return (
              <tr key={h.fifo_key}>
                <td><strong>{h.activo}</strong></td>
                <td className="num mono">{num(h.cantidad)}</td>
                <td className="num">{coverage > 0 ? eur(h.coste_medio_eur) : "—"}</td>
                <td className="num">{coverage > 0 ? eur(h.coste_base_eur) : "—"}</td>
                <td className="num" style={{ color: coverage >= 1 ? "var(--green)" : coverage > 0 ? "var(--amber)" : "var(--muted)" }}>
                  {Math.round(coverage * 100)}%
                </td>
              </tr>
              );
            })}
            {bal.data?.holdings.length === 0 && (
              <tr><td colSpan={5} className="empty">Sin tenencias a fin de {year}.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

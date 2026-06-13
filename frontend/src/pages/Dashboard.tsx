import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { eur } from "../lib";

export default function Dashboard() {
  const wallets = useQuery({ queryKey: ["wallets"], queryFn: api.listWallets });
  const report = useQuery({ queryKey: ["report", 2025], queryFn: () => api.report(2025) });

  const totalTx = (wallets.data ?? []).reduce((s, w) => s + w.tx_count, 0);
  const gain = report.data?.resumen.ganancias_capital.total ?? 0;
  const income = Object.entries(report.data?.resumen.ingresos_generales ?? {})
    .filter(([k]) => k === "total")
    .map(([, v]) => v)[0] ?? 0;

  return (
    <div>
      <h1>Resumen</h1>
      <p className="subtitle">Visión general de tu cartera y tu situación fiscal.</p>

      <div className="cards">
        <div className="card stat">
          <div className="label">Wallets sincronizadas</div>
          <div className="value">{wallets.data?.length ?? "—"}</div>
        </div>
        <div className="card stat">
          <div className="label">Transacciones</div>
          <div className="value">{totalTx.toLocaleString("es-ES")}</div>
        </div>
        <div className="card stat">
          <div className="label">Ganancia capital 2025</div>
          <div className="value" style={{ color: gain >= 0 ? "var(--green)" : "var(--red)" }}>
            {eur(gain)}
          </div>
        </div>
        <div className="card stat">
          <div className="label">Ingresos generales 2025</div>
          <div className="value">{eur(income)}</div>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Empezar</h2>
        <ol className="muted" style={{ lineHeight: 1.9 }}>
          <li><Link to="/wallets">Añade tus wallets</Link> y sincronízalas, o <Link to="/import">importa el CSV de Binance</Link>.</li>
          <li>Ve a <Link to="/reports">Informes</Link> y pulsa “Resolver precios” para valorar en EUR.</li>
          <li>Revisa lo que falte por valorar y corrígelo a mano.</li>
          <li>Descarga el informe fiscal en PDF del ejercicio.</li>
        </ol>
      </div>
    </div>
  );
}

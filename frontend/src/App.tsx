import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import Dashboard from "./pages/Dashboard";
import Wallets from "./pages/Wallets";
import Transactions from "./pages/Transactions";
import Balances from "./pages/Balances";
import Reports from "./pages/Reports";
import ImportPage from "./pages/Import";

const NAV = [
  { to: "/dashboard", label: "Resumen" },
  { to: "/wallets", label: "Wallets" },
  { to: "/transactions", label: "Transacciones" },
  { to: "/balances", label: "Balances" },
  { to: "/reports", label: "Informes" },
  { to: "/import", label: "Importar" },
];

export default function App() {
  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">Cryp<span>Tor</span>Tracking</div>
        <nav className="nav">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} className={({ isActive }) => (isActive ? "active" : "")}>
              {n.label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <main className="content">
        <Routes>
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/wallets" element={<Wallets />} />
          <Route path="/transactions" element={<Transactions />} />
          <Route path="/balances" element={<Balances />} />
          <Route path="/reports" element={<Reports />} />
          <Route path="/import" element={<ImportPage />} />
        </Routes>
      </main>
    </div>
  );
}

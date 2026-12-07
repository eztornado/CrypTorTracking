import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

export default function ImportPage() {
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [result, setResult] = useState<any>(null);

  const imp = useMutation({
    mutationFn: (file: File) => api.importBinance(file),
    onSuccess: (r) => {
      setResult(r);
      qc.invalidateQueries();
    },
    onError: (e: Error) => setResult({ error: e.message }),
  });

  return (
    <div>
      <h1>Importar</h1>
      <p className="subtitle">Carga el export de operaciones de Binance (user operation detail, .xlsx).</p>

      <div className="card">
        <input ref={fileRef} type="file" accept=".xlsx,.xls" />
        <div className="row" style={{ marginTop: 14 }}>
          <button
            className="btn"
            disabled={imp.isPending}
            onClick={() => fileRef.current?.files?.[0] && imp.mutate(fileRef.current.files[0])}
          >
            {imp.isPending ? "Importando…" : "Importar Binance"}
          </button>
        </div>
      </div>

      {result && !result.error && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Importación completada</h2>
          <table>
            <tbody>
              <tr><td>Transacciones</td><td className="num">{result.transactions}</td></tr>
              <tr><td>Movimientos</td><td className="num">{result.movements}</td></tr>
              <tr><td>Pendientes de precio</td><td className="num">{result.needs_price}</td></tr>
              <tr><td>Ya existentes (omitidas)</td><td className="num">{result.skipped_existing ?? 0}</td></tr>
              <tr><td>Legacy adoptadas</td><td className="num">{result.adopted_legacy ?? 0}</td></tr>
            </tbody>
          </table>
          {result.warnings?.length > 0 && (
            <div className="warn" style={{ marginTop: 12 }}>{result.warnings.join(" · ")}</div>
          )}
        </div>
      )}
      {result?.error && <div className="toast err">{result.error}</div>}
    </div>
  );
}

// Typed client for the CrypTorTracking backend.

export type Chain =
  | "ethereum" | "bsc" | "base" | "linea" | "arbitrum" | "polygon" | "optimism" | "avax"
  | "hype" | "solana" | "sui" | "hedera" | "binance" | "manual";

export interface Wallet {
  id: number;
  label: string;
  address: string | null;
  chain: Chain | null;
  kind: string;
  last_synced_at: string | null;
  tx_count: number;
  chains: string[];
  sync_status: "idle" | "running" | "done" | "error";
  sync_detail: string | null;
}

export interface Movement {
  id: number;
  direction: "in" | "out" | "fee";
  symbol: string;
  asset_id: number;
  amount: string;
  value_eur: string | null;
  price_eur: string | null;
  price_source: string | null;
  price_is_manual: boolean;
  needs_price: boolean;
}

export interface Transaction {
  id: number;
  datetime_utc: string;
  type: string;
  source: string;
  wallet_id: number | null;
  wallet_label: string | null;
  tx_hash: string | null;
  notes: string | null;
  movements: Movement[];
}

export interface Balance {
  fifo_key: string;
  activo: string;
  cantidad: number;
  coste_base_eur: number;
  coste_medio_eur: number;
  cobertura_coste: number;
  /** @deprecated alias of cobertura_coste kept for older responses */
  cobertura_precio: number;
}

export interface BalanceResponse {
  year: number | null;
  holdings: Balance[];
  warnings: string[];
  total_coste_base_eur: number;
  num_activos: number;
}

export interface ReportDetailRow {
  cantidad: number;
  fecha_adquisicion: string | null;
  fecha_venta: string;
  origen_compra: string;
  origen_venta: string;
  base_coste_eur: number;
  ingresos_eur: number;
  beneficio_eur: number;
  categoria: string;
  sin_precio: boolean;
  sin_precio_venta?: boolean;
  sin_coste_adquisicion?: boolean;
  completa?: boolean;
}

export interface IncompleteOperation {
  activo: string;
  fifo_key: string;
  cantidad: number;
  fecha_adquisicion: string | null;
  fecha_venta: string;
  motivo: string;
  base_coste_eur: number;
  ingresos_eur: number;
  beneficio_provisional_eur: number;
  movimiento_compra_id: number | null;
  movimiento_venta_id: number | null;
  wallet_venta_id: number | null;
}

export interface Report {
  year: number;
  resumen: {
    ganancias_capital: {
      al_contado: { precio_venta: number; coste_adquisicion: number; ganancia: number };
      regalos_enviados: { precio_venta: number; coste_adquisicion: number; ganancia: number };
      nfts?: { precio_venta: number; coste_adquisicion: number; ganancia: number };
      total: number;
      nota: string;
      provisional?: {
        precio_venta: number;
        coste_adquisicion: number;
        ganancia: number;
        operaciones_incompletas: number;
        nota: string;
      };
    };
    ingresos_generales: Record<string, number>;
    ingresos_no_imponibles: number;
    otros: { monedas_perdidas: number; monedas_robadas: number };
  };
  detalle_por_activo: Array<{
    activo: string;
    fifo_key: string;
    coste_eur: number;
    ingresos_eur: number;
    ganancia_eur: number;
    operaciones: ReportDetailRow[];
  }>;
  avisos: string[];
  filas_sin_precio: number;
  guia_renta?: {
    ganancias_patrimoniales: {
      al_contado: number; regalos_enviados: number; nfts: number;
      margenes_derivados_futuros: number; total_base_ahorro: number;
      total_provisional?: number; operaciones_incompletas?: number;
    };
    resumen_por_activo: Array<{
      activo: string; fifo_key?: string; cantidad: number; primera_compra: string | null;
      ultima_venta: string | null; precio_medio_compra_eur: number;
      precio_medio_venta_eur: number; coste_total_eur: number;
      ingresos_total_eur: number; resultado_eur: number;
    }>;
    cuadre_ok: boolean;
    casillas_ayuda: string;
  };
  adquisiciones_sin_precio?: Array<{
    movimiento_id: number;
    activo: string;
    cantidad: number;
    fecha: string;
    origen: string;
    wallet: string | null;
    tipo: string;
    tx_hash: string | null;
  }>;
  disposiciones_sin_adquisicion?: Array<{ activo: string; cantidad_sin_origen: number }>;
  operaciones_sin_valorar?: IncompleteOperation[];
  salidas_sin_emparejar?: Array<{
    activo: string;
    fifo_key: string;
    cantidad: number;
    cantidad_sin_lote: number;
    fecha: string;
    coste_base_eur: number;
    origen: string;
    movimiento_id: number | null;
    wallet_id: number | null;
  }>;
  reconciliacion?: string[];
  metodologia?: string;
}

async function http<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw new Error((detail as any).detail || `${res.status} ${res.statusText}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  listWallets: () => http<Wallet[]>("/api/wallets"),
  createWallet: (body: Partial<Wallet>) =>
    http<Wallet>("/api/wallets", { method: "POST", body: JSON.stringify(body) }),
  renameWallet: (id: number, label: string) =>
    http<{ id: number; label: string }>(`/api/wallets/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ label }),
    }),
  deleteWallet: (id: number) =>
    http<{ deleted: number }>(`/api/wallets/${id}`, { method: "DELETE" }),
  syncWallet: (id: number, reset = false) =>
    http<Record<string, unknown>>(`/api/wallets/${id}/sync${reset ? "?reset=true" : ""}`, {
      method: "POST",
    }),

  listTransactions: (params: Record<string, string | number | boolean | undefined>) => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => v !== undefined && v !== "" && q.set(k, String(v)));
    return http<Transaction[]>(`/api/transactions?${q.toString()}`);
  },
  setValuation: (movementId: number, value_eur: string) =>
    http<Movement>(`/api/transactions/movements/${movementId}/valuation`, {
      method: "PATCH",
      body: JSON.stringify({ value_eur }),
    }),

  balances: (year?: number) =>
    http<BalanceResponse>(`/api/balances${year ? `?year=${year}` : ""}`),

  report: (year: number) => http<Report>(`/api/reports/${year}`),
  reportPdfUrl: (year: number) => `/api/reports/${year}/pdf`,

  // Type B: per-wallet traced report + lineage, scoped to a year.
  reportByWallet: (walletId: number, year?: number) =>
    http<Report>(`/api/reports/by-wallet/${walletId}${year ? `?year=${year}` : ""}`),
  reportByWalletPdfUrl: (walletId: number, year?: number) =>
    `/api/reports/by-wallet/${walletId}/pdf${year ? `?year=${year}` : ""}`,
  reportByWalletLineagePdfUrl: (walletId: number, year?: number) =>
    `/api/reports/by-wallet/${walletId}/lineage/pdf${year ? `?year=${year}` : ""}`,

  resolvePrices: () =>
    http<{ resolved: number; failed: number; failures: string[] }>("/api/prices/resolve", {
      method: "POST",
    }),

  importBinance: async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch("/api/imports/binance", { method: "POST", body: form });
    if (!res.ok) throw new Error((await res.json()).detail || "Error al importar");
    return res.json();
  },
};

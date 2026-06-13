export const eur = (n: number) =>
  new Intl.NumberFormat("es-ES", { style: "currency", currency: "EUR" }).format(n);

export const num = (n: number | string, max = 8) =>
  new Intl.NumberFormat("es-ES", { maximumFractionDigits: max }).format(Number(n));

export const shortDate = (iso: string) =>
  new Date(iso).toLocaleDateString("es-ES", { day: "2-digit", month: "2-digit", year: "numeric" });

export const dateTime = (iso: string) =>
  new Date(iso).toLocaleString("es-ES", {
    day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
  });

export const truncate = (s: string | null, n = 12) =>
  !s ? "" : s.length > n * 2 ? `${s.slice(0, n)}…${s.slice(-6)}` : s;

export const YEARS = [2026, 2025, 2024, 2023, 2022, 2021];

# CrypTorTracking

Seguimiento local de carteras cripto y generación de informes fiscales españoles
(criterio **FIFO global por activo**), inspirado funcionalmente en CoinTracking
pero ejecutándose por completo en tu máquina.

## Estado actual

**Núcleo fiscal — funcional y verificado:**

- Importación del export XLSX de Binance (*user operation detail*).
- Modelo de datos canónico: `Transaction → Movement (IN/OUT/FEE)` con decimales
  exactos (sin pérdida de precisión).
- Motor **FIFO global por activo** (permuta cripto-cripto = disposición).
- Valoración histórica en EUR vía **DefiLlama** + tipo de cambio **ECB**
  (Frankfurter), con caché en SQLite y **edición/override manual**.
- Informe fiscal en **JSON y PDF** con la estructura de CoinTracking
  (ganancias de capital, ingresos generales, detalle por activo).
- Balances de cartera **por año** (lotes FIFO abiertos).
- API REST para wallets, transacciones, balances, precios e informes.

**Conectores on-chain:**

- **EVM** (BSC/BASE/LINEA vía Etherscan v2; HYPE configurable) — validado en vivo
  (14k transferencias → 5.560 tx, swaps DeFi detectados como TRADE).
- **Sui** (RPC público) — validado en vivo (SUI/USDC/CETUS/LOFI…).
- **Solana** (Helius) — integrado; requiere `HELIUS_API_KEY` (free) para sincronizar.
- Agrupación por tx hash que detecta swaps, depósitos, retiradas y comisiones.

**Frontend React** (Vite+TS): Resumen, Wallets, Transacciones (con edición manual
de valoración), Balances por año, Informes (resumen + detalle + PDF), Importar.

**Pendiente:** conector Hedera (aplazado), precios a escala para memecoins
(añadir GeckoTerminal a DefiLlama), y explorador para HyperEVM (HYPE).

## Arrancar el frontend

```bash
cd frontend
pnpm install
pnpm dev   # http://localhost:5173 (proxy /api -> backend en :8000)
```

## Stack

- **Backend:** Python 3.14 · FastAPI · SQLModel · SQLite · httpx · reportlab
- **Frontend:** React + Vite + TypeScript (en construcción)

## Arrancar el backend

```bash
cd backend
python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt
../.venv/bin/uvicorn app.main:app --reload --port 8000
```

API en `http://localhost:8000` · documentación en `http://localhost:8000/docs`.

### Flujo típico

1. `POST /api/imports/binance` — sube el `.xlsx` de Binance.
2. `POST /api/prices/resolve` — rellena valoraciones EUR automáticamente.
3. `GET  /api/prices/missing` — revisa lo que no se pudo valorar…
4. `POST /api/prices/override` — …y corrígelo manualmente.
5. `GET  /api/reports/2025` y `GET /api/reports/2025/pdf` — informe del ejercicio.
6. `GET  /api/balances?year=2025` — tenencias y coste base a fin de año.

## Configuración

Copia `backend/.env.example` a `backend/.env` y rellena las claves que tengas
(todas opcionales para el núcleo fiscal; necesarias para sincronizar cadenas).

## Privacidad

Todo es local. El `.gitignore` excluye la base de datos, el `.env` y los
ficheros de ejemplo personales (`*.xlsx`, `*.pdf`) para que nunca se suban.

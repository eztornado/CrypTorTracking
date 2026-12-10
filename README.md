# CrypTorTracking

**Seguimiento de carteras cripto y generación de informes fiscales españoles
(IRPF) con criterio FIFO, ejecutándose por completo en local.**

CrypTorTracking sincroniza tus carteras on‑chain y tu actividad en Binance,
normaliza todo en un libro contable único, calcula las ganancias y pérdidas
patrimoniales con FIFO global por activo y genera informes listos para la
declaración de la renta — sin enviar tus datos a ningún servicio externo más allá
de las consultas de precios.

Inspirado funcionalmente en CoinTracking, pero autoalojado: tu base de datos,
tus claves y tus informes permanecen en tu máquina.

---

## Características

- **Sincronización multicadena.** Una sola dirección EVM escanea automáticamente
  todas las redes EVM; soporte para Solana, Sui y Hedera.
- **Importación de Binance idempotente.** Carga el export *user operation detail*
  (`.xlsx`): depósitos, conversiones, trades, comisiones y retiradas. Reimportar
  el mismo fichero no duplica operaciones y adopta/corrige las filas antiguas.
- **Sincronización en segundo plano** con commits incrementales y progreso en vivo
  (preparada para históricos de decenas de miles de transacciones).
- **Motor FIFO global por activo**, conforme al criterio español:
  - La permuta cripto‑cripto es una disposición valorada a precio de mercado.
  - Emparejado de transferencias internas entre carteras propias (no tributan).
  - Las salidas DeFi (liquidez, contratos) consumen lote sin inventar ganancia.
  - Decimales exactos (sin pérdida de precisión por coma flotante).
- **Valoración histórica en EUR** con fuentes en cascada y caché local:
  CoinGecko Pro → DefiLlama → GeckoTerminal, más override manual.
- **Dos tipos de informe:**
  1. **Anual IRPF** de todas las cuentas para un ejercicio.
  2. **Por cartera de origen** (una wallet, un año): totales fiscales con coste
     trazado y **lineaje recursivo de permutas** hasta su origen de valor.
- **Guía para la declaración de la renta:** ganancias/pérdidas separadas (al
  contado, regalos, NFTs, márgenes/derivados/futuros), resumen agrupado por activo
  (cuadrado) y referencia de casillas del IRPF.
- **Salida en PDF y JSON**, con leyenda de carteras (nombre, red y dirección).
- **Interfaz web** para carteras, transacciones, balances por año, importación e
  informes.

---

## Arquitectura

| Capa | Tecnología |
|------|------------|
| Backend | Python 3.12+ · FastAPI · SQLModel · SQLite · httpx · reportlab |
| Frontend | React 18 · Vite · TypeScript · TanStack Query |
| Almacenamiento | SQLite local (`backend/data/cryptor.db`) |
| Despliegue | Docker · Docker Compose · Coolify |

El núcleo es un **modelo de datos canónico** (`Transaction → Movement`) en el que
aterrizan todos los orígenes de datos. Cada conector de cadena solo debe producir
transferencias normalizadas; el motor FIFO y los informes leen exclusivamente de
ese modelo.

```
backend/app/
├── models.py        Modelo canónico (Transaction, Movement, Asset, Wallet, precios)
├── config.py        Configuración (.env)
├── db.py            Motor SQLite y migraciones
├── chains/          Conectores por red (evm, ankr, solana, sui, hedera) + sync
├── ingest/          Importadores externos (binance)
├── pricing/         Valoración en EUR (proveedores en cascada + caché)
├── tax/             Motor FIFO, servicio de informes y render de PDF
└── api/             Endpoints FastAPI (wallets, transactions, prices, reports…)

frontend/src/
├── api.ts           Cliente tipado del backend
├── pages/           Dashboard, Wallets, Transactions, Balances, Reports, Import
└── App.tsx          Enrutado e interfaz
```

---

## Redes y proveedores de datos

| Red | Proveedor | Clave necesaria |
|-----|-----------|-----------------|
| Ethereum, Linea, Arbitrum, Polygon | Etherscan v2 | Etherscan (gratis) |
| Base, Optimism | Blockscout | — |
| Avalanche (AVAX) | Routescan | — |
| BSC | Ankr Advanced API | Ankr (gratis) |
| Solana | Helius | Helius (gratis) |
| Sui | Fullnode RPC público | — |
| Hedera | Mirror node público | — |
| Precios EUR | CoinGecko Pro · DefiLlama · GeckoTerminal | CoinGecko Pro (recomendada) |

Todas las claves son opcionales para el núcleo fiscal; cada una habilita la red o
fuente correspondiente.

---

## Requisitos

- Python 3.12+ (probado en 3.14)
- Node.js 20+ y `pnpm`
- Docker 24+ y Docker Compose v2 (opcional, para producción)

## Instalación y despliegue

### Backend

```bash
cd backend
python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt
cp .env.example .env          # rellena las claves que tengas (ver abajo)
../.venv/bin/uvicorn app.main:app --reload --port 8000
```

API en `http://localhost:8000` · documentación interactiva en `/docs`.

### Frontend

```bash
cd frontend
pnpm install
pnpm dev                      # http://localhost:5173
```

El servidor de desarrollo hace proxy de `/api` al backend en el puerto 8000.

### Producción

La forma recomendada es Docker: un único contenedor sirve la API y la SPA
compilada, con SQLite en un volumen persistente.

```bash
docker compose up -d --build   # http://localhost:8000
```

Para desplegarlo en **Coolify** (Docker Compose o Dockerfile, volumen
`/app/data`, HTTPS, Basic Auth y backups), sigue la guía:
[`docs/coolify.md`](docs/coolify.md).

Sin Docker, también puedes compilar el frontend y ejecutar el backend detrás de
un proxy inverso:

```bash
cd frontend && pnpm build     # genera frontend/dist
cd ../backend && ../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

FastAPI sirve `frontend/dist` automáticamente si existe. En producción define
`BASIC_AUTH_USER` y `BASIC_AUTH_PASSWORD` (recomendado) o protege la app en el
proxy.

---

## Configuración

Copia `backend/.env.example` a `backend/.env` y rellena lo que proceda:

```env
ETHERSCAN_API_KEY=      # Etherscan v2 (ETH, Linea, Arbitrum, Polygon)
ANKR_API_KEY=           # BSC (Etherscan no la cubre en plan gratuito)
HELIUS_API_KEY=         # Solana
COINGECKO_API_KEY=      # CoinGecko Pro: precios EUR históricos sin límite de fecha
# SUI_RPC_URL, HEDERA_MIRROR_BASE tienen valores públicos por defecto
```

Cómo obtener cada clave: Etherscan (`etherscan.io/apis`), Ankr (`ankr.com`),
Helius (`helius.dev`), CoinGecko Pro (`coingecko.com/api`).

---

## Uso

1. **Añade tus carteras** en la pestaña *Wallets* (una dirección EVM cubre todas
   las redes EVM) e **importa el `.xlsx` de Binance** en *Importar*.
2. **Sincroniza** cada cartera. El progreso se actualiza en vivo.
3. **Resolver precios** valora en EUR los movimientos automáticamente; lo que no
   se encuentre puede corregirse a mano en *Transacciones*.
4. **Informes:**
   - *Anual IRPF*: elige el ejercicio → ganancias de capital, ingresos y detalle.
   - *Por origen*: elige cartera + ejercicio → totales fiscales, lineaje de
     permutas y guía de la renta. Descarga el PDF completo.

### Endpoints principales

```
POST /api/imports/binance                 Importar export de Binance
POST /api/wallets/{id}/sync               Sincronizar (segundo plano)
POST /api/prices/resolve                  Valorar movimientos pendientes
GET  /api/reports/{year}[/pdf]            Informe anual (todas las cuentas)
GET  /api/reports/by-wallet/{id}[/pdf]    Informe por cartera (?year=)
GET  /api/reports/by-wallet/{id}/lineage  Lineaje de permutas hasta el origen
GET  /api/balances?year=                  Tenencias y coste base por año
```

---

## Metodología fiscal

- **FIFO global por activo**: todas las unidades de un mismo activo forman un único
  pool, ordenado cronológicamente; cada disposición consume los lotes más antiguos.
  El orden es determinista: a igual instante se procesan primero las adquisiciones
  y después las disposiciones, con el id de movimiento como desempate.
- **Permutas**: cada intercambio cripto‑cripto se trata como transmisión, valorada
  a precio de mercado en EUR en su fecha. Las dos patas principales de un trade
  comparten un único valor EUR; las comisiones se valoran al precio unitario del
  activo en ese mismo trade (no al importe total de la operación).
- **Totales completos vs. provisionales**: el total principal solo suma
  operaciones con valor de venta **y** coste de adquisición conocidos. Las
  operaciones incompletas no se valoran como 0 €: se muestran aparte, con su
  resultado provisional, para no inventar ganancias o pérdidas. Si hay alguna,
  el informe avisa de que la cifra todavía no es definitiva.
- **Coste base de tenencias**: la cantidad del balance es la suma del libro
  (entradas − salidas), mientras que el coste base sale de los **lotes FIFO
  abiertos**. Ambas vistas se concilian y se avisa de saldos negativos, cantidades
  sin lote, lotes sin cantidad o costes sin valorar.
- **Salidas no fiscales**: retiradas y salidas DeFi consumen lote sin generar
  ganancia, pero se cuantifica el coste base consumido y se avisa de las salidas
  sin lote de origen (coste desconocido, no 0 €).
- **Importación de Binance idempotente**: cada operación recibe un
  `external_id` determinista; reimportar el mismo export no duplica nada. Las
  filas creadas por versiones anteriores se **adoptan** por fecha y firma de
  patas, y se corrigen en el sitio (incluida la antigua valoración errónea de
  comisiones). Solo los créditos positivos de staking/earn son ingresos; las
  suscripciones negativas son traspasos neutros.
- **Base imponible del ahorro**: las ganancias/pérdidas patrimoniales se integran
  ahí (IRPF, Modelo 100). El informe incluye una guía con la separación por
  categorías y la referencia a las casillas del ejercicio.
- **Redondeo**: los importes monetarios se redondean a céntimos con
  `ROUND_HALF_UP` (no al par más cercano de coma flotante).

---

## Pruebas

El backend incluye una suite de `pytest` que cubre FIFO, integridad del informe,
balances, importación de Binance e idempotencia:

```bash
cd backend
python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
../.venv/bin/pytest -q
```

El workflow `.github/workflows/tests.yml` ejecuta la suite en cada push y pull
request.

---

## Privacidad

Toda la información se almacena y procesa en local. El `.gitignore` excluye la
base de datos, el archivo `.env` y los ficheros personales (`*.xlsx`, `*.pdf`)
para que nunca se publiquen. Las únicas conexiones salientes son las consultas a
los proveedores de datos de cadena y de precios.

---

## Limitaciones y aviso legal

- Algunos tokens de muy baja liquidez (memecoins exclusivos de DEX y antiguos)
  pueden no tener precio histórico en ninguna fuente gratuita; esos movimientos se
  marcan como pendientes de valoración y pueden completarse manualmente.
- El emparejado de transferencias internas y la traza de procedencia son
  heurísticos; conviene revisarlos en escenarios DeFi complejos.
- **CrypTorTracking no es asesoramiento fiscal.** Es una herramienta de cálculo y
  organización de datos. Verifica siempre los resultados y la numeración de
  casillas vigente con un asesor profesional antes de presentar tu declaración.

---

## Licencia

Uso personal. Define aquí la licencia que prefieras antes de distribuir.

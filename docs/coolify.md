# Despliegue con Docker y Coolify

CrypTorTracking se despliega como **un único contenedor**: FastAPI sirve la API
y, en el mismo origen, la SPA de React ya compilada. La base de datos SQLite vive
en un volumen persistente.

```text
Coolify / Traefik (HTTPS)
        │
        ▼
┌─────────────────────────────┐
│ contenedor :8000            │
│  FastAPI  /api/*            │
│  React    /*                │
│  SQLite   /app/data/*.db    │
└─────────────────────────────┘
        │
        ▼
volumen cryptor-data → /app/data
```

## Requisitos

- Un servidor con Coolify instalado.
- Un dominio o subdominio apuntando al servidor.
- Opcional: claves de Etherscan, Ankr, Helius y CoinGecko Pro.

## Opción A — Coolify con Docker Compose (recomendada)

1. En Coolify crea un recurso **Docker Compose** desde el repositorio Git.
2. Selecciona la rama que quieras desplegar.
3. Usa `docker-compose.yml` como fichero de Compose.
4. Configura el puerto **8000** (o el valor de `PORT` si lo cambias).
5. El `docker-compose.yml` ya declara el volumen `cryptor-data` montado en
   `/app/data`; no añadas otro storage para esa ruta.
6. Configura las variables de entorno (ver tabla).
7. Asigna el dominio y activa HTTPS en Coolify.
8. Despliega. El primer arranque crea las tablas automáticamente.

El healthcheck usa `GET /api/health` y no requiere autenticación.

## Opción B — Coolify con Dockerfile

1. Crea un recurso **Dockerfile** desde el repositorio.
2. Dockerfile: `Dockerfile`.
3. Puerto: **8000**.
4. Añade el volumen persistente `cryptor-data` en `/app/data`.
5. Configura las variables de entorno.
6. Asigna dominio y activa HTTPS.

## Variables de entorno

| Variable | Obligatoria | Descripción |
|----------|-------------|-------------|
| `BASIC_AUTH_USER` | Recomendada | Usuario de HTTP Basic Auth. |
| `BASIC_AUTH_PASSWORD` | Recomendada | Contraseña de HTTP Basic Auth. |
| `DATABASE_URL` | No | Por defecto `sqlite:////app/data/cryptor.db`. |
| `STATIC_DIR` | No | Por defecto `/app/frontend/dist`. |
| `CORS_ORIGINS` | No | Solo si sirves el frontend desde otro dominio. |
| `ETHERSCAN_API_KEY` | No | Ethereum, Linea, Arbitrum y Polygon. |
| `ANKR_API_KEY` | No | BSC. |
| `HELIUS_API_KEY` | No | Solana. |
| `COINGECKO_API_KEY` | No | Precios históricos EUR. |
| `HYPEREVM_EXPLORER_BASE` | No | Explorador de HyperEVM, si aplica. |
| `SOLANA_RPC_URL` | No | RPC público por defecto. |
| `SUI_RPC_URL` | No | Fullnode público por defecto. |
| `HEDERA_MIRROR_BASE` | No | Mirror node público por defecto. |
| `PORT` | No | Puerto interno; por defecto `8000`. |

### Autenticación

La aplicación no tiene cuentas de usuario. Si va a estar accesible desde
Internet, define **ambas** variables:

```env
BASIC_AUTH_USER=tu-usuario
BASIC_AUTH_PASSWORD=una-contraseña-larga
```

Con ellas activas, el navegador pedirá credenciales antes de cargar la SPA y la
API. `/api/health` queda excluido para que Docker/Coolify pueda comprobar el
servicio. Si defines solo una de las dos variables, la aplicación no arranca para
evitar una falsa sensación de seguridad.

También puedes proteger la aplicación desde Coolify (Basic Auth del proxy) en
lugar de usar estas variables.

## Persistencia y copias de seguridad

Todo el estado vive en `/app/data`:

- `cryptor.db` — base de datos SQLite.
- `cryptor.db-wal` y `cryptor.db-shm` — WAL de SQLite mientras el contenedor
  está en marcha.

Opciones de backup:

1. **Backup del volumen desde Coolify** (recomendado).
2. Copia consistente con la API de backup de SQLite:

   ```bash
   docker compose exec app python -c \
     "import sqlite3; src=sqlite3.connect('/app/data/cryptor.db'); \
      dst=sqlite3.connect('/app/data/backup.db'); src.backup(dst); dst.close()"
   docker compose cp app:/app/data/backup.db ./cryptor-backup.db
   ```

3. Si copias el fichero a mano, **detén el contenedor antes** para que el WAL
   se haya consolidado.

## Actualizar

```bash
git pull
docker compose up -d --build
```

En Coolify, lanza un nuevo despliegue tras actualizar la rama. El volumen
`cryptor-data` se conserva entre despliegues.

## Desarrollo local con Docker

```bash
docker compose up --build
```

Abre `http://localhost:8000`. Para desarrollo con recarga caliente sigue usando
`uvicorn --reload` + `pnpm dev` (ver README).

## Limitaciones de producción

- **Una sola réplica.** SQLite y el estado de las sincronizaciones en segundo
  plano viven en el proceso. No escales horizontalmente ni ejecutes varias
  réplicas sobre el mismo fichero.
- **Proxy inverso.** El contenedor arranca Uvicorn con `--proxy-headers` para
  respetar `X-Forwarded-*` de Coolify/Traefik.
- **Ficheros subidos.** La importación de Binance usa `/tmp` dentro del
  contenedor; no se persiste.
- **Secretos.** No copies `backend/.env` dentro de la imagen: usa variables de
  entorno de Coolify. El `.dockerignore` ya excluye `.env`, bases de datos,
  exports y PDFs.

## Solución de problemas

- **El healthcheck falla:** revisa `docker compose logs app` y que el puerto
  configurado coincida con `PORT`.
- **Permiso denegado en `/app/data`:** si usas un bind mount en lugar de un
  volumen, dale permisos al UID `10001`:
  `sudo chown -R 10001:10001 ./data`.
- **404 al recargar una ruta de la SPA:** el contenedor debe servir
  `frontend/dist`; comprueba que `STATIC_DIR` apunta a `/app/frontend/dist`.
- **Cambios que no aparecen:** fuerza rebuild sin caché:
  `docker compose build --no-cache && docker compose up -d`.

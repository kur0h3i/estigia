# Estigia

Mapa de topología de tu red: equipos de la LAN (escáner ARP), tu tailnet de Tailscale y las VMs de Proxmox, con estado online/offline. Un solo `estigia.py` (solo librería estándar), frontend SVG sin dependencias ni build, ~128 MB de RAM.

Todo es opcional: con solo `SCAN_NETS` ya ves tu LAN; Tailscale y Proxmox se activan si los configuras.

## Instalar (Docker)
    git clone <este repo> estigia && cd estigia
    cp .env.example .env          # ajusta BIND y SCAN_NETS (mira tu interfaz con `ip -br a`)
    docker compose up -d --build
Abre `http://<BIND>:8110`. Usa `network_mode: host` y `NET_RAW` para que `arp-scan` vea la LAN real.

- **Sin Tailscale:** quita del compose la línea del socket de `tailscaled`; si el fichero no existe, Estigia sigue sin él.
- **Con Tailscale:** ver la sección siguiente.
- **Proxmox:** crea un token de solo lectura (rol `PVEAuditor`) y pon `PVE_URL` y `PVE_TOKEN` en `.env`.
- **Varias redes:** instala un agente en cada una (`deploy/estigia-agent.service`, sin Docker) y apunta a ellos con `SCAN_PEERS`. ARP no cruza routers.
- **Nombres de tus equipos:** copia `known.json.example` a `data/known.json`.

## Añadir Tailscale
Estigia lee la lista de equipos de tu tailnet del socket local de `tailscaled`, así que **el servidor donde corre debe tener Tailscale instalado y conectado**; no hace falta clave ni token.
1. Instala Tailscale en el servidor y entra en tu tailnet: `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`.
2. Comprueba que existe `/var/run/tailscale/tailscaled.sock` (es la ruta habitual; si la tuya es otra, cambia las dos partes de la línea del volumen en `docker-compose.yml` y pon `TS_SOCKET` en `.env`).
3. Opcional, para servir el mapa solo por la tailnet: `BIND=$(tailscale ip -4)` en `.env`. Así solo lo ven tus equipos de Tailscale.
4. `docker compose up -d --build`. Los equipos de la tailnet salen en el mapa con su estado online/offline; los que comparten IP pública con una red escaneada se agrupan en ella.
5. Opcional: `HIDE_TAGS=tag:sidecar` oculta equipos con esa etiqueta (p. ej. sidecars que solo dan un nombre a un servicio).
Con varias redes, el agente de cada una escucha en su IP de Tailscale y el servidor principal lo indica en `SCAN_PEERS=http://100.x.y.z:8110`.
Si no tienes Tailscale, no hagas nada: sin el socket Estigia arranca igual con la LAN y Proxmox.

## Ver varias redes en un mismo mapa
ARP solo ve su propia red, así que hace falta un **agente** en cada red (casa, oficina, lab) y un servidor **principal** que los junta. Cada agente es una copia de Estigia que solo escanea; el principal le pide `/api/scan` y dibuja cada red en su recuadro (la misma `192.168.1.0/24` en dos sitios sale como dos redes distintas).
1. **Conectividad.** El principal debe poder abrir `http://<ip-agente>:8110`. Lo más simple es Tailscale en todos los servidores (ver sección anterior), o una VPN. No abras ese puerto a internet: `/api/scan` no tiene login y lista IP y MAC de la red.
2. **Agente (en cada red).** Con Docker, el mismo compose; sin Docker, `deploy/estigia-agent.service` (necesita `arp-scan`). Su `.env`:

        BIND=100.64.0.2             # su IP de Tailscale/VPN, distinta en cada agente: así se identifica su escaneo
        SITE_NAME=Internet · Oficina  # nombre de ese sitio, distinto en cada uno
        SCAN_NETS=eth0=192.168.0.0/24 # su interfaz y su red

3. **Principal.** Añade en su `.env` las URL de los agentes, separadas por coma:

        SCAN_PEERS=http://100.64.0.2:8110,http://100.64.0.3:8110

   Reinicia (`docker compose up -d`). Si un agente cae, el mapa sigue y sale un aviso con su URL.
4. Un servidor puede ser a la vez principal y agente de su propia red: pon `SCAN_NETS` y `SCAN_PEERS` a la vez.
5. Proxmox es independiente: un solo `PVE_URL` en el principal basta para todo el clúster, si el principal llega a él.

### Ejemplo: servidor de casa + lab con Proxmox en otro sitio
Dos sitios, y los dos usan `192.168.1.0/24`. El servidor de casa (IP de tailnet `100.64.0.1`) es el principal y el lab (`100.64.0.2`, con Proxmox y dos puentes) es un agente.

`.env` del **servidor de casa** (principal, con Docker):

    BIND=100.64.0.1
    SITE_NAME=Internet · Casa
    SCAN_NETS=eth0=192.168.1.0/24
    SCAN_PEERS=http://100.64.0.2:8110
    PVE_URL=https://100.64.0.2:8006       # Proxmox del lab, visto desde el principal
    PVE_TOKEN=usuario@pve!mapa=SECRETO

Servicio del **lab** (agente sin Docker, `deploy/estigia-agent.service` con estas líneas):

    Environment="SITE_NAME=Internet · Lab" BIND=100.64.0.2 PORT=8110 "SCAN_NETS=vmbr0=192.168.1.0/24,vmbr1=10.10.10.0/24"

Resultado: un recuadro «Casa» con su `192.168.1.0/24`, otro «Lab» con su `192.168.1.0/24` y su `10.10.10.0/24`, la tailnet como zona aparte, y las VMs de Proxmox colgando del puente (red) que usan. En el lab solo corre el agente: no hace falta abrir su puerto a nadie salvo al servidor de casa (que va por la tailnet).

## Sin Docker
    python3 estigia.py     # necesita `arp-scan` si usas SCAN_NETS; PYTHONPATH=. python3 -m pytest tests

## Opciones (todas apagadas por defecto, ver `.env.example`)
- `DB_FILE`: historial SQLite con primera/última vez visto y eventos. Si el contenedor corre como root, no abras el fichero con otro usuario mientras corre.
- `ALERT_URL` / `ALERT_GRACE`: aviso por webhook estilo ntfy cuando un equipo aparece o desaparece.
- `ADMIN_TOKEN`: permite editar nombres desde la interfaz (`POST /api/label`).
- `DOCKER_SOCK`: muestra contenedores como nodos. **Dar el socket equivale a dar root del host.**
- `/api/ports?ip=X` prueba ~25 puertos comunes, solo en IPs del mapa y una vez cada 5 s por IP. `/api/export?format=json|csv` y exportar SVG desde la interfaz.

## Seguridad
El mapa **no tiene login de lectura**: cualquiera que alcance el puerto ve tu red. Por defecto escucha en `127.0.0.1`; sírvelo solo por una red de confianza (tailnet, VPN) y nunca lo expongas a internet. El servicio va sin HTTPS: no reutilices `ADMIN_TOKEN` en ningún otro sitio.

## Licencia
MIT, ver `LICENSE`.

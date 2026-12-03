# Low-cost AWS deployment (single EC2 host)

This deployment runs Django, PostgreSQL, and Caddy on one small Amazon Linux
EC2 instance using Docker Compose. Caddy obtains and renews the HTTPS
certificate automatically. PostgreSQL is not exposed to the internet, and its
data is stored in a persistent Docker volume.

This is a low-cost **single-server** setup, not a highly available production
architecture. An instance or disk failure can make the app unavailable. Keep
off-instance database backups and monitor AWS charges; EC2, its EBS disk, a
public IPv4 address, and backup storage may incur charges.

## 1. Prepare AWS networking

1. Launch a small Amazon Linux EC2 instance in a region close to the hardware
   and users. Attach an appropriately sized EBS volume.
2. Allocate and associate a stable Elastic IP so DNS and hardware configuration
   do not break if the instance restarts.
3. Configure the instance security group to allow inbound TCP 80 and 443 from
   the internet. Allow TCP 22 only from your own current IP address. Do not
   open ports 8000 or 5432.
4. Create an `A` record such as `api.your-domain.com` pointing to the Elastic
   IP. Wait for DNS to resolve before starting Caddy.
5. Install Docker Engine and its Compose plugin using the official instructions
   for your selected Amazon Linux release. Add your SSH user to the Docker
   group if appropriate, then reconnect so the group change takes effect.

## 2. Configure secrets and the app

Copy the backend project to the EC2 instance, then run these commands from its
`Hydro-Project` directory:

```sh
sudo mkdir -p /opt/hydro/secrets
sudo chown "$USER":"$USER" /opt/hydro/secrets
cp .env.aws.example .env.aws
chmod 600 .env.aws
```

Copy the Firebase service-account JSON to
`/opt/hydro/secrets/firebase-service-account.json` over SSH/SCP. Restrict its
ownership and permissions so only the Django container's non-root user (UID
10001) can read it (`sudo chown 10001 /opt/hydro/secrets/firebase-service-account.json`
and `sudo chmod 400 /opt/hydro/secrets/firebase-service-account.json`). Never
commit or put the file in the Docker image. It is mounted read-only into the
Django container. Use the Firebase project that matches the Android app.

Edit `.env.aws` and set:

- `DJANGO_SECRET_KEY` to a new, private random value.
- `DB_PASSWORD` to a separate, strong, private database password.
- `DOMAIN` and `DJANGO_ALLOWED_HOSTS` to the DNS name pointing at this server.
- `CORS_ALLOWED_ORIGINS` to `https://localhost` for the Capacitor Android
  app; add the exact HTTPS origin too if a web frontend will call the API.
- `CSRF_TRUSTED_ORIGINS` to the API domain and the app origin as shown.
- `FIREBASE_PROJECT_ID` and the service-account path if different from the
  example.

Keep `.env.aws` private (`chmod 600`); it contains production credentials.
`DJANGO_DEBUG=False` and `SECURE_SSL_REDIRECT=True` must remain enabled.

## 3. Start and check the services

From the backend project directory:

```sh
docker compose --env-file .env.aws -f docker-compose.aws.yml up -d --build
docker compose --env-file .env.aws -f docker-compose.aws.yml ps
curl --fail https://api.your-domain.com/health/
```

The health endpoint should return `{"status": "ok"}`. Django migrations and
static-file collection run when the web container starts. Check service logs
with:

```sh
docker compose --env-file .env.aws -f docker-compose.aws.yml logs --tail=100 web caddy db
```

Create the first Django admin account after the services are healthy:

```sh
docker compose --env-file .env.aws -f docker-compose.aws.yml exec web python manage.py createsuperuser
```

The admin page is `https://api.your-domain.com/admin/`.

## 4. Configure the Android app and device

Build the Android app against the HTTPS API hostname, not a development LAN IP
or `localhost`. From the frontend project directory, set the build environment
before building:

```powershell
$env:REACT_APP_BACKEND_URL = "https://api.your-domain.com"
npm run build
npx cap sync android
```

Then build and install a new APK. Replace the sample hostname with the real
domain. An APK already built with a local IP continues to use that old address.

Register each hardware device in the admin/app as `MONITOR` (telemetry) or
`CONTROL` (relay commands), provision a separate device key for it, and store
that key securely on the device. Configure the C program to use HTTPS and send
the `X-Device-Key` header. The API routes and JSON contracts are documented in
[DEVICE_CONTROL.md](./DEVICE_CONTROL.md). Verify the live telemetry and
command acknowledgement paths with the actual board after deployment.

## 5. Updates and backups

To deploy an update, copy the new backend source to the instance and run:

```sh
docker compose --env-file .env.aws -f docker-compose.aws.yml up -d --build
```

Back up PostgreSQL regularly and store copies somewhere other than this EC2
instance (for example, a private S3 bucket with restricted access and a
lifecycle policy). A manual compressed dump can be created with:

```sh
mkdir -p /opt/hydro/backups
docker compose --env-file .env.aws -f docker-compose.aws.yml exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  | gzip > "/opt/hydro/backups/hydro-$(date +%F-%H%M%S).sql.gz"
```

Test restoring a backup before relying on it. A Docker volume alone is not a
backup.

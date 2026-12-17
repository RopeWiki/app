The following instructions assume an Ubuntu based OS, running on either a server, virtual machine, or WSL instance.

The starting point is a vanilla Ubuntu environment, and the end goal is a locally running copy of ropewiki.

### Firewall the system

If the system is not externally accessible, this step can be skipped.

As root (e.g. `sudo -s`) run:

```bash
ufw default deny incoming  # Block everything incoming
ufw default allow outgoing  # Allow everything outgoing
ufw allow OpenSSH  # Allow SSH to host machine
ufw allow 80/tcp  # Allow http
ufw allow 443/tcp  # Allow https
ufw allow 22001/tcp  # Allow SSH directly to backup containers
ufw allow 8080/tcp  # Optionally, direct debugging of webserver
ufw enable  # Enable firewall
```
---

### Install Prerequisites Tools

``` bash
# Basic tools
apt install python3 git rsync zstd
```

Follow the appropriate instructions for installing docker, e.g. [for Ubuntu](https://docs.docker.com/engine/install/ubuntu/#install-using-the-repository).

Clone this repo to somewhere convenient.  Standard server deployments use `/rw/app`.

```bash
cd /
mkdir ./rw
git clone https://github.com/RopeWiki/app.git ./rw/app
```

---
### Create a Site Config

For each deployment of RopeWiki there are a number of settings which are defined in a `site_config` file. These are specific to the site (e.g. domain name, directory locations, etc) but importantly do not include secrets (e.g. passwords, keys, etc).

The name of the file will be used as part of the naming scheme of the containers, e.g. `dev` will become `dev-ropewiki_webserver-1`, and also provided as a parameter to the `deploy_tool.py` command later on.

Copy or modify an existing config, e.g. [dev.json](../site_configs/dev.json) and modify it to suit your needs.

A standard location to keep all the external RopeWiki data is helpful (logs, images, etc), and `./rw/mount` will be assumed as this path for the rest of the instructions.

```
./rw/app
./rw/mount/images
./rw/mount/sqlbackup
[...]
```

---

### Transfer site data

To restore the production site, you will require access to the backups, [documented here](backups.md), which can be arranged by an existing admin for you.

#### Database restore
The database can be automatically restored from a compressed `.sql` file.

```bash
# Figure out which is the newest backup.
FILE=$(ssh backupreader@app.ropewiki.com -p 22001 ls backups | grep all-backup | sort | tail -n 1)

# Copy it locally
rsync -avz -e "ssh -p 22001" backupreader@app.ropewiki.com:backups/$FILE ./rw/mount/sqlbackup
```

#### Images restore
```bash
# Copy all images across (Note: this is over 70GB!).
rsync -avz --exclude='BALLAST_DELETE_IF_OUT_OF_SPACE' -e "ssh -p 22001" backupreader@app.ropewiki.com:images/* ./rw/mount/images/
```

---

### Mandatory Secrets

Deployment credentials are loaded from `site_configs/secrets/<SITE_NAME>.json`, where `SITE_NAME` is the name of the site config without its `.json` extension (e.g. `dev` or `prod`).

From `/rw/app`, copy [the secrets template](../site_configs/secrets/example.json.template) and fill in the credentials:

```bash
# Set SITE_NAME to your site config name, e.g. SITE_NAME=dev.
cp site_configs/secrets/example.json.template site_configs/secrets/$SITE_NAME.json
```

- `WG_DB_PASSWORD`: password for the `ropewiki` database user.
- `RW_ROOT_DB_PASSWORD`: password for the `root` database user.
- `RW_SMTP_USERNAME`: username for logging into the SMTP relay.
- `RW_SMTP_PASSWORD`: password for logging into the SMTP relay.
- (Optional) `RW_SMTP_HOST` and `RW_SMTP_PORT`: SMTP relay settings, defaulting to `smtp.gmail.com` and `587`. Use strings for both values.

The database passwords can be custom when creating a new database, but must match the production values after restoring a production database. For a developer deployment, use fake SMTP credentials to stop users receiving notifications.

Secret files are excluded from git tracking and Docker build contexts. Do not commit deployment credentials.

---

### Starting the site

The `deploy_tool.py` command is used for nearly all management of the RopeWiki containers. It loads the site's JSON secrets file and passes its values to Docker Compose as environment variables, ensuring secrets aren't stored persistently in our docker images.

```bash
# Run these commands from /rw/app.
# $SITE_NAME is the name of your site config and matching secrets file.
# For example: SITE_NAME=dev

# Build the docker containers (fyi, `dc` refers to `docker compose`)
# TODO: Talk about how ghcr.io images can now be used to avoid rebuilding locally
./deploy_tool.py $SITE_NAME dc build

# Initialize the database configuration
./deploy_tool.py $SITE_NAME create_db

# Restore the production database. (This will automatically find the
# newest backup file in your `sql_backup_folder` folder.
./deploy_tool.py $SITE_NAME restore_db

# ALTERNATIVELY: restore an absolutely minimal mediawiki database. This is
# useful for testing changes to the infrastructure which don't require site data.
./deploy_tool.py $SITE_NAME restore_empty_db

# Start all the containers
./deploy_tool.py $SITE_NAME start_site
```
***

### Testing

If everything has started successfully the site should be reachable via `http://$hostname/`.

If the containers are all running (`docker ps -a`) but something doesn't work, the first things to check are the protocol and hostname. They both form part of the webserver's initial redirect.

```bash
# Requests without a page name should get redirected to "Main Page".
$ curl -v http://localhost 2>&1 | grep -i location
< location: http://localhost/Main_Page

# Try requesting http://localhost/Main_Page directly and compare the results.
```

***

### TLS Support

Production reliably deploys and renews TLS certifications using a weekly cron job:

```
docker compose -p prod exec ropewiki_reverse_proxy certbot --nginx --non-interactive -d ropewiki.com -d www.ropewiki.com -d tiles.ropewiki.com
```

However the method for generic development instances is broken (it doesn't automatically renewal, requires human input, and has inflexible subdomain support). The old instructions are kept here for when future improvement happens:

1. Enable TLS with `python3 deploy_tool.py <SITE_NAME> enable_tls`
    1. Note that the certs should be persisted in `${proxy_config_folder}/letsencrypt`; select option 1 to reinstall the
       existing cert if prompted
    1. Enable redirection (option 2) when prompted
    1. Verify success by visiting `https://<hostname>`
    1. Create cronjob to automatically update certificates
        1. From this working directory, run `python3 deploy_tool.py <SITE_NAME> add_cert_cronjob`
        1. To edit or delete crontabs, `crontab -e`

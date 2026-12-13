# Backup and restore

Back up **Postgres and the server data directory together**. Stop the carapace server first and leave it stopped until you have both copies. Postgres stays up for the dump. This is a cold backup, not a way to take snapshots while people are using carapace.

This covers [Docker Compose on a fresh host](#docker-compose) and [reinstalling the same Helm release](#kubernetes) in the same namespace and cluster, both with the bundled Postgres. Use the same carapace version and Postgres major. It doesn't cover external Postgres, SQLite, changing clusters, namespaces or release names, or moving between Compose and Kubernetes. Copying a live SQLite database file alone isn't a consistent backup: committed changes can still be in the write-ahead log.

## What survives

- **Postgres** holds accounts, settings, sessions (including private ones), approvals and history, automations, memory, artifact shares and API key hashes.
- **The server data directory** holds each user's knowledge repo under `knowledges/`, including `.git`, uploads and downloads under `sessions/<id>/files/`, the signing secret in `auth/session_secret` and the generated push key in `notifications/vapid_private_key.pem`. Keep hidden files, ownership and permissions.
- **Git alone is partial recovery.** An [upstream remote](git.md#remote-branch) gives you what reached that branch, not local-only changes. [Conversation snapshots](sessions.md#knowledge-commits) don't restore live sessions or their files. Private sessions get no new snapshots. Switching to private leaves existing copies in the current tree and Git history, even if you later delete the private session.
- **Unpushed sandbox work isn't covered.** Commit and push anything you need from `/workspace` to the server before the backup. The Compose archive below skips sandbox workspaces. Kubernetes [session PVCs](kubernetes.md#storage) are separate from the server PVC. Redis and the [builder store](builder.md#binary-cache) can be rebuilt, provided the pinned skill sources and build inputs are still available.

Keep the deployment files, exact image versions, secrets and access to your external vault separately. That includes credential files and any supplied push key outside the data directory. The Bitwarden CLI volume isn't a backup of the vault. Treat the dump, data archive and saved configuration as secrets. Use private, encrypted storage off the machine you're backing up.

## Before you stop the server

Wait for turns to finish. Pause scheduled work, stop anyone else writing to the database or repositories and keep deployment automation from restarting the server. Record a session and a file you can check afterwards. Use a new, empty backup directory outside the data tree. In the examples, set `backup` to its absolute path on the machine running the commands. Use Bash, `umask 077` and stop at the first error. Don't mix files from different runs.

**Before starting a restored server**, keep clients out and isolate it from live Git remotes and other external services until you've reconciled the restored state. Startup isn't read-only: it runs migrations, can [pull from and push to remotes](git.md#what-happens-on-startup) and by default destroys sandboxes whose sessions aren't in the database. Never start against an empty database or point a test restore at live sandboxes.

## Docker Compose

### Back up Compose

Use GNU tar from the directory containing `docker-compose.yml` on the Linux host. Match the workspace only at the root of each session, not a directory with the same name inside a knowledge repo.

```bash
umask 077
docker compose stop carapace
docker compose exec -T postgres pg_dump -U carapace -Fc carapace > "$backup/carapace.dump"
sudo tar --anchored --no-wildcards-match-slash \
  --exclude='data/sessions/*/workspace' -cf - data > "$backup/data.tar"
```

Keep `.env` and any Compose overrides with your deployment secrets. After both copies succeed, `docker compose start carapace` brings the original server back. If you use the optional Bitwarden service, check that it can reach the vault again.

### Restore Compose

On a fresh host, use the same checkout and pinned images, not a moving `latest`. Restore `.env` and your overrides. Check the [Docker socket group](quickstart.md#1-create-your-env) on the new host. Start with **no** `./data` and a new Compose project with no existing `pgdata` volume.

```bash
docker compose --profile build pull
docker compose up -d --wait postgres
docker compose exec -T postgres pg_restore -U carapace -d carapace \
  --single-transaction --no-owner < "$backup/carapace.dump"
sudo tar --numeric-owner -xpf - < "$backup/data.tar"
```

Check that UID/GID `999:999` can write to `./data` and that the knowledge repos and session files are in it, not in `./data/data`. Only then run `docker compose up -d` with your usual service options and [check the restore](#check-the-restore).

## Kubernetes

> **Untested:** The Helm restore procedure below hasn't been verified end to end. Don't rely on it for recovery yet.

The examples use the [Helm quick start](kubernetes.md#quick-start) names: release and namespace `carapace`, database and role `carapace`. Substitute your actual names throughout. Keep your chart version, values, referenced Secrets and ConfigMaps, including the [Postgres credentials](kubernetes.md#database). A password generated for a new database doesn't change the password in an existing one.

### Access the server volume while the server is stopped

Save this as `data-pod.yaml`. The temporary pod mounts only `carapace-data`, runs as the server user and provides GNU tar. Use it only while the server pod is gone. It has access to every user's files.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: carapace-data-copy
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 999
    runAsGroup: 999
    fsGroup: 999
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: copy
      image: debian:bookworm-slim
      command: ["sleep", "infinity"]
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: carapace-data
```

### Back up Kubernetes

```bash
umask 077
helm get values carapace -n carapace -o yaml > "$backup/values.yaml"
kubectl -n carapace scale deployment/carapace --replicas=0
kubectl -n carapace wait --for=delete pod --timeout=2m \
  -l app.kubernetes.io/instance=carapace,app.kubernetes.io/component=server
kubectl -n carapace exec deployment/carapace-postgres -- \
  pg_dump -U carapace -Fc carapace > "$backup/carapace.dump"
kubectl -n carapace create -f data-pod.yaml
kubectl -n carapace wait --for=condition=Ready pod/carapace-data-copy --timeout=2m
kubectl -n carapace exec carapace-data-copy -- \
  tar -C /data --exclude=./lost+found -cf - . > "$backup/data.tar"
kubectl -n carapace delete pod carapace-data-copy --wait
```

Once both copies are safe, return the original server to service with `kubectl -n carapace scale deployment/carapace --replicas=1`.

### Restore Kubernetes

[Helm uninstall keeps the server and Postgres PVCs](../charts/carapace/README.md#uninstall). If both survived intact and all you need is a reinstall, reuse them with the same release, values and matching Secrets. Don't import the backup over live data.

For recovery from the backup, start with the release absent, the original namespace and external Secrets in place and **empty** storage for `carapace-data` and `carapace-postgres`. Have the storage administrator set aside any retained volumes first. Don't delete your only copy. Keep GitOps reconciliation paused.

The chart normally starts the server immediately. Save this Helm 3 post-renderer as `hold-server` to install with zero server replicas. It uses [Mike Farah's yq](https://mikefarah.gitbook.io/yq/) v4. The selector matches the server Deployment, not Postgres.

```sh
#!/bin/sh
exec yq eval '(select(.kind == "Deployment" and .metadata.labels."app.kubernetes.io/component" == "server") | .spec.replicas) = 0' -
```

Set `version` to the original chart version. Reinstall, wait for the database and check that the server is still at zero replicas:

```bash
chmod +x hold-server
helm install carapace oci://ghcr.io/thiesgerken/charts/carapace \
  -n carapace --version "$version" -f "$backup/values.yaml" --post-renderer ./hold-server
kubectl -n carapace rollout status deployment/carapace-postgres --timeout=3m
kubectl -n carapace get deployment carapace
```

Expect `0/0` ready. With the server still stopped, restore both copies:

```bash
kubectl -n carapace exec -i deployment/carapace-postgres -- \
  pg_restore -U carapace -d carapace --single-transaction --no-owner < "$backup/carapace.dump"
kubectl -n carapace create -f data-pod.yaml
kubectl -n carapace wait --for=condition=Ready pod/carapace-data-copy --timeout=2m
kubectl -n carapace exec -i carapace-data-copy -- \
  tar -C /data --no-overwrite-dir -xpf - < "$backup/data.tar"
kubectl -n carapace delete pod carapace-data-copy --wait
```

After both restores succeed, run the upgrade **without** `--post-renderer` to return the server to one replica:

```bash
helm upgrade carapace oci://ghcr.io/thiesgerken/charts/carapace \
  -n carapace --version "$version" -f "$backup/values.yaml"
kubectl -n carapace rollout status deployment/carapace
```

## Check the restore

Sign in with an existing account. Open a session from before the backup, check its history and download a file. Check a local knowledge commit, an artifact and an automation. A fresh login alone doesn't test the data directory.

A rollback can bring back revoked API keys, old public share links and OAuth refresh tokens that have already been used. A revoked [session cookie](auth.md#session-cookies) can work again if it hasn't expired. Before admitting clients, reapply account and password changes, invalidate affected logins and revoke keys and shares again where necessary.

Reconnect providers and OAuth accounts as needed. Check Git remotes and schedules before restoring outside access. Restoring a session doesn't undo anything the agent already did elsewhere.

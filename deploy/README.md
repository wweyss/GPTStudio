# Secure AEZA deployment setup

The deployment workflow is intentionally disabled until the server-side SSH
account and GitHub Actions secrets are configured. Set the repository Actions
variable `DEPLOY_ENABLED=true` only after completing this guide.

## 1. Generate a dedicated SSH key

Generate an Ed25519 key pair on a trusted local computer:

```bash
ssh-keygen -t ed25519 -C github-actions-gptstudio -f gptstudio_deploy
```

Keep the private key (`gptstudio_deploy`) private. It will be stored only as
the GitHub Actions secret `DEPLOY_SSH_KEY`. The public key
(`gptstudio_deploy.pub`) is installed on the Russian VPS.

## 2. Install the root-owned deployment script

After this PR is merged, run on the Russian VPS as root:

```bash
git -C /opt/gptstudio/app fetch origin main
git -C /opt/gptstudio/app show origin/main:deploy/gptstudio-deploy.sh > /usr/local/sbin/gptstudio-deploy
chown root:root /usr/local/sbin/gptstudio-deploy
chmod 0750 /usr/local/sbin/gptstudio-deploy
```

The script:
- refuses to deploy from a branch other than `main`;
- refuses to overwrite unexpected local changes;
- preserves and explicitly passes `/opt/gptstudio/app/.env` to every Docker Compose operation, matching the environment used by the currently running container;
- builds and replaces only the Compose service `bot`;
- checks that the newly built image does not contain `/app/.env`;
- attempts to restore the previous bot image if the new container fails;
- removes the legacy bot image after a successful startup check (the old image
  was built before the secret-excluding `.dockerignore` existed);
- never runs `docker compose down` and never recreates PostgreSQL, Redis or Xray.

The currently running container has `/app/.env` even though that path is not a
volume mount. With the current Dockerfile's `COPY . .`, this means the file was
copied into the existing image. The host file is now mode `0600`, and the new
build excludes it. The existing evidence does not show that the image was ever
pushed to a registry or committed to GitHub. If the old image was exported,
pushed, or shared outside this VPS, rotate the credentials it contained. Docker
build cache may retain an old layer; after confirming the new bot is stable,
an administrator may clear unused build cache with `docker builder prune -a`.
This removes build cache, not containers or volumes. Do not use
`docker system prune`.

## 3. Create a restricted deployment account

Run as root on the Russian VPS:

```bash
id -u gptdeploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash gptdeploy
install -d -o gptdeploy -g gptdeploy -m 0700 /home/gptdeploy/.ssh
touch /home/gptdeploy/.ssh/authorized_keys
chown gptdeploy:gptdeploy /home/gptdeploy/.ssh/authorized_keys
chmod 0600 /home/gptdeploy/.ssh/authorized_keys
```

Add the public key as a forced command. Replace the placeholder with the
complete single-line contents of `gptstudio_deploy.pub`:

```text
command="/usr/bin/sudo -n /usr/local/sbin/gptstudio-deploy",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty,no-user-rc ssh-ed25519 AAAA_REPLACE_WITH_PUBLIC_KEY github-actions-gptstudio
```

Append that single line to
`/home/gptdeploy/.ssh/authorized_keys`. Do not remove existing authorized
keys belonging to other administrators.

## 4. Allow only the deployment script through sudo

Create `/etc/sudoers.d/gptstudio-deploy`:

```sudoers
gptdeploy ALL=(root) NOPASSWD: /usr/local/sbin/gptstudio-deploy ""
```

Then validate it:

```bash
chmod 0440 /etc/sudoers.d/gptstudio-deploy
visudo -cf /etc/sudoers.d/gptstudio-deploy
```

Do not add the deployment user to the `docker` group. The forced SSH key can
invoke only the root-owned deployment script, without a shell, TTY, agent
forwarding or port forwarding.

## 5. Add GitHub Actions secrets and variable

In the repository, open **Settings → Secrets and variables → Actions**.

Add these repository secrets:

| Name | Value |
|---|---|
| `DEPLOY_HOST` | Russian VPS IP address |
| `DEPLOY_PORT` | `22` (or the configured SSH port) |
| `DEPLOY_USER` | `gptdeploy` |
| `DEPLOY_SSH_KEY` | Full private key from `gptstudio_deploy` |
| `DEPLOY_KNOWN_HOSTS` | Verified SSH host-key line(s) for the VPS |

Obtain the host key with `ssh-keyscan`, but compare its fingerprint with the
fingerprint already trusted for this VPS before saving it. Do not disable
`StrictHostKeyChecking`.

Add this repository Actions variable:

| Name | Value |
|---|---|
| `DEPLOY_ENABLED` | `true` |

Until `DEPLOY_ENABLED=true` is set, CI runs but the deployment job is skipped.

## 6. First deployment

Before enabling automatic deployment, verify the server-side script and
restricted SSH key manually. Then merge a reviewed change into `main` or run
the workflow manually from the `main` branch.

The workflow first installs dependencies, runs `py_compile`, builds the
Docker image and verifies that `/app/.env` is absent. Deployment runs only
after those checks pass.

The Compose file remains at `/opt/gptstudio/docker-compose.yml`; it is not
copied into the repository by this change. Persistent application data remains
at `/opt/gptstudio/data`.

## If deployment stops on an untracked ..env.swp

Keep the clean-tree check enabled. A Vim swap can contain credentials and
unsaved settings. On the host, have the editing user check whether the .env
session is active. Finish that session normally, or recover pending edits
privately with the owner before moving a stale swap to restricted storage
outside the checkout. Never print its contents in CI. Verify a clean working
tree and the deployed revision before scheduling another release.

For 0057_refund_events_vk, keep the pre-migration backup. Drain older payment
workers before enabling the new handler. Do not mix versions processing refunds.
Compare old partial refunds marked for reconciliation with the provider records
before any manual balance adjustment. Historical notes hold rounded credits only.

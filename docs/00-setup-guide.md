# 00 — Setup guide (do this once)

You need two things: a **GitHub repository** (where the code and pipelines live) and a **Linux VM** (where the webmail and the monitoring stack run).

---

## A. GitHub repository

1. Go to <https://github.com/new>.
   - Name: `webmail-secops`
   - Visibility: **Public** is easiest. Code Scanning (SARIF upload) and secret scanning are free on public repos. On a private repo they require GitHub Advanced Security.
   - Do **not** add a README or .gitignore (we already have them).
2. On your laptop, unzip `webmail-secops.zip`, then:

   ```bash
   cd webmail-secops
   git init -b main
   git add .
   git commit -m "Step 1-2: architecture + instrumented Flask webmail"
   git remote add origin https://github.com/<your-user>/webmail-secops.git
   git push -u origin main
   ```

3. In the repo, open **Settings → Code security** and enable **Dependency graph**, **Dependabot alerts**, **Secret scanning** and **Push protection**. These come free on public repos and add a second layer on top of our own pipeline.

> Branch protection on `main` (required checks) is configured in Step 6, once the checks exist.

---

## B. The VM

**Size:** 4 vCPU, 8 GB RAM, 40 GB disk, **Ubuntu 24.04 LTS** (22.04 also works).
Options: VirtualBox/VMware on your laptop, a university server, or any cloud VM.

### 1. Install Docker Engine + Compose plugin

```bash
# Official Docker repository
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
 | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Run docker without sudo (log out / in afterwards)
sudo usermod -aG docker $USER
```

Check: `docker run --rm hello-world` and `docker compose version`.

### 2. Install Python (to run the app and tests locally during development)

```bash
sudo apt-get install -y python3 python3-venv python3-pip
```

### 3. Clone the repo on the VM

```bash
git clone https://github.com/<your-user>/webmail-secops.git
cd webmail-secops
```

The GitHub Actions **self-hosted runner** is installed on this VM in Step 7. Nothing to do for it yet.

---

## ✅ Checkpoint

- [ ] Repo pushed to GitHub, security features enabled
- [ ] VM running, `docker compose version` works
- [ ] Repo cloned on the VM

Then continue with [`02-webmail.md`](02-webmail.md).

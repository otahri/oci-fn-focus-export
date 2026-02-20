# OCI Functions tutorial (Oracle Linux VM): export FOCUS reports to your Object Storage bucket

This repository contains an **OCI Function written in Python** (`func.py`) that **copies FinOps FOCUS billing reports** from the Oracle-managed reporting bucket into a bucket **you own**.

This README is a step-by-step, copy/paste friendly tutorial targeted at engineers who will:

1. Provision an **OCI Compute instance (Oracle Linux)** to act as a build/deploy workstation (a “jump box”).
2. Install the required tooling (**OCI CLI, Fn CLI, Podman**).
3. Create the required OCI resources (bucket, dynamic group, policies, function application).
4. Deploy and run the function, then optionally schedule it.

---

## What you will set up

**Goal:** Every day (or on demand), copy FOCUS report objects for a given date from the source reporting bucket to a destination bucket.

**How it works (high level):**

* The function uses **Resource Principals** (`get_resource_principals_signer()`), meaning:
  * **No API keys** are stored in code.
  * Access is controlled through **Dynamic Groups** + **IAM Policies**.
* The function lists objects under:
  * `FOCUS Reports/YYYY/MM/DD` in the **reporting bucket**
* It streams each object directly to your bucket (no `/tmp` usage).

---

## Repo contents

* `func.py` — the OCI Function handler.
* `func.yaml` — function metadata (runtime, memory, entrypoint).
* `requirements.txt` — Python dependencies (`fdk`, `oci`).
* `backfill_focus.sh` — helper script to backfill multiple days (invokes function for a range of offsets).

---

## Prerequisites checklist

You need:

* OCI tenancy access with permissions to create:
  * Compute instance
  * Object Storage bucket
  * Functions application & function
  * (Optional) Resource Scheduler schedule
  * IAM dynamic groups and policies
* A network path from your build VM to:
  * **OCIR** (`<region-key>.ocir.io`)
  * **Functions API** (`https://functions.<region>.oci.oraclecloud.com`)

You will collect these values up front:

* `TENANCY_OCID`
* `COMPARTMENT_OCID` (where your Function and destination bucket live)
* `REGION` (example: `eu-frankfurt-1`)
* `REGION_KEY` (example: `fra`, `iad`)
* `DEST_NAMESPACE` (Object Storage namespace; same as `oci os ns get`)
* `DEST_BUCKET` (bucket you create)
* `REPORTING_BUCKET` (OCID of the tenancy that hosts the Oracle-managed reporting bucket for FOCUS/CUR)
  * In many setups, this is the **billing / reporting tenancy OCID**.
  * Ask your FinOps/Billing admin if you’re unsure.

---

## Step 1 — Provision the Oracle Linux build VM

This VM is only used to install tooling and deploy the function.

1. OCI Console → **Compute** → **Instances** → **Create instance**
2. Image: **Oracle Linux 9**
3. Shape suggestion: `VM.Standard.E5.Flex` (2 OCPUs, 8–16GB RAM)
4. Networking:
   * Put it in a subnet with outbound connectivity (Public + IGW, or Private + NAT Gateway).
5. Add your SSH public key
6. After creation, SSH to it and install basics:

```bash
sudo dnf update -y
sudo dnf install -y git jq python3 podman
python3 --version
podman --version
```

> `jq` is used by `backfill_focus.sh` to pretty-print function responses.

---

## Step 2 — Install OCI CLI on the VM

Install:

```bash
curl -L https://raw.githubusercontent.com/oracle/oci-cli/master/scripts/install/install.sh | bash
```

Then ensure `~/.local/bin` is on PATH (installer prints exact instructions), and verify:

```bash
oci --version
```

### Configure the OCI CLI

Run:

```bash
oci setup config
```

Upload the generated public key in OCI Console → **Identity & Security** → **Users** → your user → **API Keys**.

Verify the CLI works:

```bash
oci iam region list
oci os ns get
```

---

## Step 3 — Install Fn CLI

Fn is used to build and deploy the function image.

```bash
curl -LSs https://raw.githubusercontent.com/fnproject/cli/master/install | sh
sudo mv fn /usr/local/bin/fn
fn version
```

### Configure Fn to use Podman

On Oracle Linux, Podman is usually preferred.

```bash
export FN_CONTAINER_ENGINETYPE=podman
fn update context container-enginetype podman 2>/dev/null || true
```

> We still explicitly set the context later. This environment variable is the most reliable “first step”.

---

## Step 4 — Create destination Object Storage bucket

Pick a compartment where you want to store exported FOCUS reports.

Example (CLI):

```bash
export COMPARTMENT_OCID="ocid1.compartment.oc1..xxxxx"
export DEST_BUCKET="focus-reports"

oci os bucket create \
  --compartment-id "$COMPARTMENT_OCID" \
  --name "$DEST_BUCKET"

oci os ns get
```

Record the namespace from `oci os ns get`:

```bash
export DEST_NAMESPACE="<your-namespace>"
```

---

## Step 5 — IAM: Dynamic Group and Policies (Resource Principals)

The function runs as an OCI resource (principal type: `fnfunc`). You grant permissions via:

* **Dynamic Group** containing the function
* **Policies** allowing access to Object Storage

### 5.1 Create a Dynamic Group for the function

OCI Console → **Identity & Security** → **Dynamic Groups** → Create.

Example name:

* `dg-focus-export-fn`

Matching rule (limit to your compartment):

```text
ALL {resource.type = 'fnfunc', resource.compartment.id = '<COMPARTMENT_OCID>'}
```

### 5.2 Policies

Create a policy in the **tenancy**.

#### Permit the function to write into your destination bucket

```text
Allow dynamic-group dg-focus-export-fn to manage object-family in compartment <COMPARTMENT_NAME>
```

#### Permit the function to read FOCUS objects from the reporting tenancy 

Add this:

```text
define tenancy reporting as ocid1.tenancy.oc1..aaaaaaaaned4fkpkisbwjlr56u7cj63lf3wffbilvqknstgtvzub7vhqkggq
endorse dynamic-group dg-focus-export-fn to read objects in tenancy reporting
```

> `ocid1.tenancy.oc1..aaaaaaaaned4fkpkisbwjlr56u7cj63lf3wffbilvqknstgtvzub7vhqkggq` is the OCID of the billing/reporting tenancy that hosts the Oracle-managed FOCUS reporting bucket.

---

## Step 6 — Create an OCIR repo and Auth Token

Fn deploy pushes a container image to **Oracle Container Image Registry (OCIR)**.

1. OCI Console → **Identity & Security** → **Users** → your user → **Auth Tokens** → Generate token
2. Decide an OCIR repo path. Example:

```text
<region-key>.ocir.io/<tenancy-namespace>/focus-functions
```

Login with Podman:

```bash
export REGION_KEY="fra"                       # example
export TENANCY_NAMESPACE="$DEST_NAMESPACE"    # often same as Object Storage namespace

podman login "$REGION_KEY".ocir.io
```

* Username: `<tenancy-namespace>/<your-oci-username>`
* Password: (the Auth Token value)

---

## Step 7 — Create and configure the Functions application (Fn context)

### 7.1 Create or select the Fn context

```bash
fn create context oci --provider oracle || true
fn use context oci
```

### 7.2 Update context settings

```bash
export REGION="eu-frankfurt-1"  # example
export COMPARTMENT_OCID="ocid1.compartment.oc1..xxxxx"
export SUBNET_OCID="ocid1.subnet.oc1..xxxxx"            # subnet where functions run
export OCIR_REPO="$REGION_KEY".ocir.io/"$TENANCY_NAMESPACE"/focus-functions

fn update context oracle.compartment-id "$COMPARTMENT_OCID"
fn update context oracle.subnet-id "$SUBNET_OCID"
fn update context api-url "https://functions.$REGION.oci.oraclecloud.com"
fn update context registry "$OCIR_REPO"
fn update context oracle.profile DEFAULT
fn update context container-enginetype podman
```

### 7.3 Create the Functions application

Pick an app name:

```bash
export APP_NAME="focus-export-app"
fn create app "$APP_NAME"
```

If you must force the subnet(s) with annotations:

```bash
fn create app "$APP_NAME" \
  --annotation oracle.com/oci/subnetIds='["'$SUBNET_OCID'"]'
```

---

## Step 8 — Deploy this repository as a function

Clone the repo on the VM (or copy the files):

```bash
git clone <YOUR_GIT_URL>
cd <repo-folder>

# should show: func.py, func.yaml, requirements.txt, backfill_focus.sh
ls -la
```

Deploy:

```bash
fn -v deploy --app "$APP_NAME"
```

Expected result:

* Fn builds a container image using `requirements.txt`
* Pushes it to OCIR
* Creates/updates the function in your application

---

## Step 9 — Configure the function (required keys)

Go to OCI Console → **Developer Services → Functions** → your application → your function → **Configuration**.

Set these **configuration variables**:

| Key | Required | Example | Meaning |
|---|---:|---|---|
| `DEST_NAMESPACE` | Yes | `mytenancynamespace` | Destination Object Storage namespace |
| `DEST_BUCKET` | Yes | `focus-reports` | Destination bucket name |
| `REPORTING_BUCKET` | Yes | `ocid1.tenancy.oc1..aaaa...` | OCID of the tenancy hosting the Oracle-managed reporting bucket |
| `DAYS_OFFSET` | No | `1` | Copy reports for “today - N days” |

Why `REPORTING_BUCKET` is required:

* In the Oracle-managed setup, the reporting bucket name is the **tenancy OCID**.
* This repo intentionally does **not** hard-code it.

Recommended runtime settings:

* Timeout: **300s** (increase if you have many objects)
* Memory: adjust in `func.yaml` if needed (default 256MB)

### Configure via CLI (optional)

You can also set configuration keys via the `fn` CLI:

```bash
fn config function "$APP_NAME" focus-export DEST_NAMESPACE "$DEST_NAMESPACE"
fn config function "$APP_NAME" focus-export DEST_BUCKET "$DEST_BUCKET"
fn config function "$APP_NAME" focus-export REPORTING_BUCKET "$REPORTING_BUCKET"
fn config function "$APP_NAME" focus-export DAYS_OFFSET "1"

# Inspect current config
fn inspect function "$APP_NAME" focus-export | jq '.config'
```

---

## Step 10 — Test (manual invoke + logs)

### Invoke the function to get the latest available report

The function copies reports for:

* `target_day = today - DAYS_OFFSET`

In practice, “latest available” often means using a small delay because the upstream billing pipeline may publish/complete files with a lag.

Recommended approach:

1. Start with `DAYS_OFFSET=1` (most common safe default)
2. If you consistently see `listed = 0`, try `2` or `3`
3. If you want the newest possible and your region publishes faster, try `1`, then `0`

Copy/paste commands:

```bash
# set offset to a common default for “latest available”
fn config function "$APP_NAME" focus-export DAYS_OFFSET 1

# invoke (returns JSON body)
fn invoke --output json "$APP_NAME" focus-export | jq -r '.body' | jq .
```

To quickly “probe” which offset currently has data, run:

```bash
for d in 1 2 3 4 5; do
  echo "Testing DAYS_OFFSET=$d"
  fn config function "$APP_NAME" focus-export DAYS_OFFSET "$d" >/dev/null
  fn invoke --output json "$APP_NAME" focus-export | jq -r '.body' | jq -c '{message, listed, copied}'
done
```

Then keep the smallest `DAYS_OFFSET` that reliably returns `listed > 0`.

Invoke from your VM:

```bash
fn invoke "$APP_NAME" focus-export
```

Example successful response:

```json
{"message":"Processed files successfully","listed":2,"copied":2}
```

View logs:

```bash
fn logs "$APP_NAME" focus-export --since 30m
```

Verify destination bucket objects:

```bash
oci os object list -bn "$DEST_BUCKET" --all | jq '.data[] | .name'
```

---

## Step 11 — Backfill historical days (optional)

This repo includes `backfill_focus.sh` which:

* sets `DAYS_OFFSET` for a range of days
* invokes the function for each day
* restores the value at exit

Usage:

```bash
chmod +x backfill_focus.sh

# Backfill from 30 days ago down to 3 days ago
./backfill_focus.sh 30 3
```

Notes:

* Backfill can take time and may hit timeout if you have many objects per day.
* Consider temporarily increasing function timeout/memory.

---

## Step 12 — Schedule daily runs

You can schedule the function using **Resource Scheduler**.

High-level steps:

1. OCI Console → **Developer Services → Resource Scheduler**
2. Create a Schedule:
   * Target resource type: **Function**
   * Target: your function OCID
   * Cron: e.g. `0 3 * * *` (daily 03:00 UTC)
3. Ensure IAM allows Resource Scheduler to invoke functions in your tenancy.

Because Resource Scheduler policy scoping varies, coordinate with IAM admins to:

* identify the scheduler principal OCID
* add the minimal `manage functions-family` permission for that principal

Example policy pattern you might be asked to implement (replace the OCID):

```text
Allow any-user to manage functions-family in tenancy where all {
  request.principal.type = 'resourceschedule',
  request.principal.id = '$RESOURCE_SCHEDULE_OCID'
}
```

---

## Security & operations recommendations

* Prefer **Resource Principals** (already used here) over user API keys.
* Keep policies least-privilege:
  * scope to the compartment and bucket where possible
* Enable function logs in OCI Logging, and create alarms for:
  * invocation errors
  * missing daily objects
* Treat this VM as a build host:
  * restrict inbound SSH
  * patch regularly
  * rotate auth tokens

---

## Appendix — What the function actually does

In `func.py`, the handler:

1. Reads config from `ctx.Config()`:
   * destination namespace/bucket
   * reporting bucket OCID
   * optional offset
2. Lists objects in the reporting bucket for a specific day prefix
3. Streams each object into your destination bucket

---

# 10 · Deployment Modes: Local Mac and AWS

DollarGuru runs in one of two deployment modes. Both use the **same container images, the same code and the same iOS app**. The mode only selects which adapters sit behind a few ports (`SecretStore`, `KeyProvider`, `BlobStore`, `InboundMail`, `BackupTarget`) and where the stack runs. Decision record: ADR-023. Local Mac stays the default for Phases 0–4 (ADR-021).

| | **Local Mac** (default) | **AWS** (`ca-central-1`, Montreal) |
|---|---|---|
| Who it suits | One household, data kept on your own hardware | Hands-off availability (no laptop sleep, travel or power cuts), or the first step towards distribution |
| Compute | Docker Compose on your Mac (or a Mac mini), started by launchd | **Personal profile:** one EC2 `t4g.small` running the same Compose file. **Distribution profile:** ECS Fargate (arm64) |
| Database | PostgreSQL 19 container, `pgdata` volume | Amazon RDS for PostgreSQL, same major version as the container (Single-AZ personal, Multi-AZ distribution) |
| Documents and raw payloads | `blobs` volume, per-file envelope encryption | S3 bucket (SSE-KMS, versioning, Block Public Access) **plus** the same per-file envelope encryption |
| Envelope key wrapping | `kek_v1` from the age-encrypted vault (identity in the macOS Keychain) | AWS KMS customer-managed key (`GenerateDataKey` / `Decrypt`) |
| Secrets (Plaid, Anthropic, APNs, IMAP logins) | age-encrypted vault, decrypted into a RAM-only volume (`SecretStore=files`) | AWS Secrets Manager, encrypted with the KMS key (`SecretStore=aws`) |
| Inbound email (ADR-022) | Forwarding addresses as plus-addresses on one household mailbox, polled over IMAP | SES email receiving on `in.<your-domain>` → S3 (KMS) → job; optional per-person IMAP routes polled the same way as local |
| Access from the iPhone | Tailscale only, `dollarguru.<tailnet>.ts.net` | **Personal:** Tailscale on the EC2 host, same name, no inbound security-group rules. **Distribution:** ALB + AWS WAF, public HTTPS |
| Admin access | Your Mac | AWS Systems Manager Session Manager (no SSH port) |
| Backups | restic → external drives (one offsite), monthly restore drill | RDS automated backups with point-in-time restore (7 days) + nightly restic of `pg_dump` and blobs to a separate, versioned S3 bucket (noncurrent versions kept 35 days); monthly restore drill into a scratch Compose project on the host |
| Logs and alerts | Console health page + push on failure | Same, plus CloudWatch Logs and a few CloudWatch alarms |
| Where your data lives | Your Mac in Ontario | AWS Canada (Central), in Canada |

---

## 1. Mode selection in code

- One setting, `DG_DEPLOY_MODE=local|aws`, in the host profile (`infra/hosts/mac.env`, `infra/hosts/aws.env`). The composition root picks adapters from it. No business code checks the mode.
- Ports and their adapters:

| Port | `local` | `aws` |
|---|---|---|
| `SecretStore` | `files` on every local host (the identity sits in the Keychain on macOS, a TPM2 systemd credential on Linux) | `aws` (Secrets Manager) |
| `KeyProvider` (wraps per-file data keys) | vault master key | KMS CMK |
| `BlobStore` | filesystem volume | S3 |
| `InboundMail` | `imap_poll` | `ses_s3` (plus `imap_poll` for per-person IMAP routes) |
| `BackupTarget` | restic → local path | restic → S3 (versioned bucket) |

- Each adapter has a contract test that runs against the local implementation in CI. The AWS adapters run the same contract tests against LocalStack in CI and against a throwaway AWS account in a manual pre-switch check. Synthetic Rivera data only.
- Infrastructure as code: OpenTofu modules `infra/tofu/aws-personal/` and `infra/tofu/aws-distribution/` (VPC, EC2 or ECS, RDS, S3, KMS, Secrets Manager, SES rule set, IAM least-privilege roles, CloudWatch alarms, an AWS Budgets alert). Nothing in AWS is created by hand.
- INV-10 still holds: the IAM policies grant no payment, transfer or trading permissions, and none exist in the code.

## 2. Local Mac mode

Unchanged from ADR-021 and `02-system-architecture.md` §6: Compose project `dollarguru-prod` on your Mac, Tailscale-only through a sidecar node, Keychain-held vault identity, restic to the internal disk plus an S3 `ca-central-1` copy (M0.6), monthly restore drill. A Mac mini at home is the same mode on different hardware.

**Outbound connections (M1.2).** Besides the bank aggregators, the worker calls `api.anthropic.com` when you ask Claude to read a statement PDF no template knows. From M1.8 it also asks Claude for categories of unrecognized shops, once people agree to that (off by default). Set `DG_LLM_EXTRACTION=off` on the API to turn that offer off; without an `anthropic_api_key` in the vault the worker reports it as unavailable. Spend is capped per household per month (`DG_LLM_MONTHLY_CAP_USD`, default 5).

**Monthly cost (estimate):**

| Item | Monthly |
|---|---|
| Hosting | $0 (the Mac is already on) |
| Extra electricity for the stack | About CA$1–3 (rough estimate: an extra 10–20 W around the clock at Ontario residential rates) |
| Backups | $0/month (external drives are a one-time purchase) |
| Optional: encrypted offsite copy to S3 (restic, about 50 GB, `ca-central-1` Standard at US$0.025/GB-month) | About US$1.50 |
| **Hosting subtotal** | **About $0–3** |

## 3. AWS mode

```mermaid
flowchart LR
    subgraph Tailnet["Tailscale tailnet (private)"]
        PH["iPhone<br/>(Tailscale app)"]
    end
    subgraph AWS["AWS ca-central-1 (personal profile)"]
        subgraph VPC["VPC · public subnet, no inbound rules"]
            EC2["EC2 t4g.small (arm64)<br/>Compose: api · agent (Guru) · mcp · worker · dispatcher<br/>+ tailscale sidecar"]
        end
        subgraph Private["private subnets"]
            RDS["RDS PostgreSQL<br/>db.t4g.micro, encrypted (KMS)"]
        end
        S3B["S3: blobs<br/>SSE-KMS, versioned"]
        S3K["S3: backups<br/>versioned"]
        S3M["S3: inbound mail"]
        KMS["KMS CMKs<br/>data · backups"]
        SM["Secrets Manager"]
        SES["SES receiving<br/>in.&lt;your-domain&gt;"]
        CW["CloudWatch Logs + alarms"]
    end
    PH --- EC2
    EC2 --> RDS
    EC2 --> S3B & S3K & SM & KMS & CW
    SES --> S3M --> EC2
    EC2 -- "outbound only" --> Ext["Plaid · Anthropic · APNs · BoC Valet · IMAP"]
```

**Personal profile** (above) is the cheapest fully-AWS setup that keeps today's security posture: no public ingress, the same Tailscale name, and the iOS app unchanged. **Distribution profile** is what ADR-020 asks for before anyone outside the household uses DollarGuru: ECS Fargate across two availability zones, Multi-AZ RDS, an Application Load Balancer with AWS WAF, a NAT gateway for the private tasks, and public HTTPS.

### 3.1 Monthly cost, AWS personal profile

Prices are **AWS on-demand list prices for `ca-central-1`** from the AWS Price List API (offer files published Dec 10–11, 2026), in **US dollars, before 13% HST**, using 730 hours a month. Usage figures are estimates for two adults.

| Service | Sizing | Unit price | Monthly |
|---|---|---|---|
| EC2 | 1 × `t4g.small` (2 vCPU, 2 GiB), Linux | $0.0184/h | $13.43 |
| EBS | 20 GB gp3 root volume | $0.088/GB-mo | $1.76 |
| Public IPv4 | 1 address (outbound and Tailscale) | $0.005/h | $3.65 |
| RDS for PostgreSQL | `db.t4g.micro` Single-AZ | $0.018/h | $13.14 |
| RDS storage | 20 GB gp3 (minimum) | $0.127/GB-mo | $2.54 |
| RDS backups | 7-day retention, within the free allowance (equal to DB storage) | — | $0.00 |
| S3 | About 20 GB Standard (blobs, backups, inbound mail) + about 50k requests | $0.025/GB-mo; $0.0055 per 1k PUT | $0.80 |
| KMS | 2 customer-managed keys + about 100k requests | $1/key-mo; $0.03 per 10k requests | $2.30 |
| Secrets Manager | About 6 secrets | $0.40/secret-mo | $2.40 |
| SES receiving | About 1,000 messages and 1,500 chunks | $0.0001/message; $0.00009/chunk | $0.25 |
| CloudWatch | About 1 GB logs ingested + 5 alarms | $0.55/GB; $0.10/alarm | $1.10 |
| ECR | About 2 GB of images | $0.10/GB-mo | $0.20 |
| Route 53 | 1 hosted zone (MX for SES, DKIM) | $0.50/zone-mo | $0.50 |
| Data transfer out | Well under the 100 GB/month free allowance | — | $0.00 |
| **Hosting subtotal** | | | **About US$42** |

Notes:
- `db.t4g.micro` has 1 GiB of memory, which is enough for two users. Moving to `db.t4g.small` ($0.035/h) adds about US$12.
- A 1-year Compute Savings Plan or RDS reserved instance would lower the EC2 and RDS lines. That saving is not counted here.
- New-account AWS credits are not counted.
- Set an AWS Budgets alert at US$60.

### 3.2 Monthly cost, AWS distribution profile (for comparison, ADR-020)

Same price source and assumptions. This is the floor for a small number of users and grows with usage.

| Service | Sizing | Monthly |
|---|---|---|
| ECS Fargate (arm64) | api × 2 (0.5 vCPU, 1 GB each), agent, worker (0.5 vCPU, 1 GB each), scheduler, mcp (0.25 vCPU, 0.5 GB each): 2.5 vCPU, 5 GB in total, at $0.03565/vCPU-h and $0.00389/GB-h | $79.26 |
| Application Load Balancer | 1 ALB ($0.02475/h) + about 1 LCU ($0.0088/LCU-h) | $24.49 |
| AWS WAF | 1 web ACL ($5) + 5 rules ($1 each) + about 1M requests | $10.60 |
| RDS for PostgreSQL | `db.t4g.small` Multi-AZ ($0.07/h) + 50 GB Multi-AZ gp3 ($0.254/GB-mo) | $63.80 |
| NAT gateway | 1 × ($0.05/h) + about 10 GB processed ($0.05/GB) | $37.00 |
| Public IPv4 | 3 addresses (ALB in 2 AZs, NAT) | $10.95 |
| S3, KMS, Secrets Manager, CloudWatch | About 100 GB, 3 keys and 1M requests, 10 secrets, 5 GB logs and 10 alarms | $18.25 |
| SES, ECR, Route 53 | | $1.50 |
| **Hosting subtotal** | | **About US$246** |

Commercial aggregators (Flinks, SnapTrade, paid Plaid), a pen test and other Distribution Gate items are extra.

### 3.3 Costs common to both modes

These are the same wherever the stack runs (see `04-technology-and-infrastructure.md` §3):

| Item | Monthly |
|---|---|
| Anthropic API (Haiku 5.5 for categorization and narration, Sonnet 5.5 for Guru chats, with prompt caching) | About US$2–10, with a hard cap set |
| Apple Developer Program (US$99/year) | About US$8 |
| Plaid Trial (≤10 Items) | $0 |
| Domain (needed for SES receiving in AWS mode; optional locally) | About US$1 |
| **Common subtotal** | **About US$11–19** |

### 3.4 All-in comparison

| Mode | Hosting | Common | **All-in per month** |
|---|---|---|---|
| Local Mac | $0–3 | US$11–19 | **About US$10–20** |
| Local Mac + S3 offsite backup | About US$1.50 | US$11–19 | **About US$12–21** |
| AWS personal profile | About US$42 | US$11–19 | **About US$53–61** |
| AWS distribution profile | About US$246 | US$11–19 | **About US$257–265** (before commercial aggregators) |

All AWS figures exclude HST. Re-check them in the AWS Pricing Calculator at switch time, because list prices change.

## 4. Switching modes

Switching uses the same backup-and-restore path as `runbooks/host-migration.md`:
1. `make tofu-apply PROFILE=aws-personal` creates the AWS resources.
2. Stop the local stack and take a final backup (`make prod-stop && make backup`).
3. Restore `pg_dump` into RDS (`make restore TARGET=rds`), and copy `blobs` to S3.
4. `make rewrap-keys FROM=vault TO=kms`: decrypt each per-file data key with the vault master key and wrap it again with KMS. The files themselves are not re-encrypted.
5. Load the secrets into Secrets Manager (`make secrets-push TARGET=aws`).
6. Move the Tailscale name `dollarguru.<tailnet>.ts.net` to the EC2 host. The iPhone app needs no change.
7. Forwarding addresses: in local mode they are plus-addresses on the household mailbox. In AWS mode, either keep polling that mailbox (no change for anyone) or move each route to `<token>@in.<your-domain>` and have each person update their forwarding filter once. The tokens stay the same.
8. Run the restore drill and the INV tests against the new host before deleting the local data.

Going back from AWS to local is the same steps in reverse (`rewrap-keys FROM=kms TO=vault`).

## 5. What AWS mode changes for privacy and security

- Your full financial data is then stored with AWS in Canada. ADR-021 chose not to do this during the personal phase. AWS mode is available, not the default, and choosing it is a decision for the owner.
- KMS key policy: only the host's IAM role can use the data key. Deleting the key is a 30-day scheduled action, and CloudTrail logs every key use.
- No inbound security-group rules in the personal profile. Administration goes through SSM Session Manager, and Tailscale ACLs limit who can reach the API.
- RDS encrypted with the KMS key, not publicly accessible, TLS enforced (`rds.force_ssl=1`). The app connects as a non-owner role, so RLS applies exactly as it does locally.
- S3 buckets: Block Public Access, SSE-KMS, versioning; the backup bucket keeps noncurrent versions for 35 days, so a bad prune or a compromised host can't destroy recent backups outright.
- The "Data leaving the host" row in `06-security-and-privacy.md` adds AWS as a processor in this mode.

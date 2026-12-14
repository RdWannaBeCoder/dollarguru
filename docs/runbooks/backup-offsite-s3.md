# Runbook · Turn on the offsite S3 copy

Protects against a lost, stolen or dead laptop (`docs/specs/M0.6.md` §4.7). AWS only ever sees restic ciphertext. This is not AWS mode (ADR-023): the stack stays on the Mac. OpenTofu replaces these steps in M0.9. Cost: a few GB in S3 Standard in `ca-central-1`, well under US$1/month.

## 1. Bucket (AWS console, region ca-central-1)
1. Create bucket `dollarguru-backup-<random>`: Block all public access **on**, Bucket Versioning **on**, default encryption SSE-S3.
2. Lifecycle rule "expire old versions": permanently delete **noncurrent** versions after 35 days, and delete expired delete markers. (A deleted or overwritten object stays recoverable for 35 days.)

Object Lock is deliberately not used: restic must delete its own lock files, which Object Lock would block. Instead the Mac's key cannot delete anything except lock files, and versioning keeps every overwritten object for 35 days.

## 2. IAM user `dollarguru-backup` (programmatic access only)
Inline policy (replace the bucket name):
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
     "Resource": "arn:aws:s3:::BUCKET"},
    {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"],
     "Resource": "arn:aws:s3:::BUCKET/restic/*"},
    {"Effect": "Allow", "Action": ["s3:DeleteObject"],
     "Resource": "arn:aws:s3:::BUCKET/restic/locks/*"}
  ]
}
```
Create an access key for it.

## 3. On the Mac
```bash
make secrets-set NAME=restic_s3_access_key_id
make secrets-set NAME=restic_s3_secret_access_key
# infra/hosts/mac.local.env:
#   DG_BACKUP_OFFSITE_REPO=s3:s3.ca-central-1.amazonaws.com/BUCKET/restic
make prod-up
make backup-copy        # initialises the S3 repo (same chunker as the primary) and copies every snapshot
make drill              # now restores from S3
```

## Retention offsite
The Mac's key cannot delete, so `forget`/`prune` never run on the S3 repo automatically and it only grows (slowly: restic deduplicates). Once a year, with a separate admin key on a trusted machine: `restic -r s3:... forget --keep-daily 7 --keep-weekly 8 --keep-monthly 12 --prune`.

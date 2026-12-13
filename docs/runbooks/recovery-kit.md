# Runbook · The recovery kit

`make secrets-init` prints two lines once. Together they are the **only** way to read your backups:

| Line | What it opens | Where it also lives |
|---|---|---|
| `vault identity: AGE-SECRET-KEY-1…` | The age-encrypted vault (`~/Library/DollarGuru/vault/secrets.age`, and a copy in every backup) | macOS Keychain item `ca.dollarguru.vault` (Linux: TPM2-sealed `/etc/dollarguru/vault-identity.cred`) |
| `restic password: …` | The restic repositories (internal disk, S3 copy, drives) | Inside the vault (`restic_password`) |

Store both in your password manager as one secure note, titled "DollarGuru recovery kit". Never in the repo, email, chat or a cloud note.

## Why two
Restoring on a new machine needs the restic password to read the backup, and the identity to open the vault that comes out of it (which holds the database passwords and every provider token). Neither is useful alone.

## Checks
- The monthly drill unlocks the vault **copy from the backup** with the identity on this host. If it fails with "the recovery-kit identity does not open the backed-up vault", the Keychain item and the vault have drifted: stop and investigate before the next backup ages out.
- `make secrets-list` shows the entry names (never values).

## Rotating
- **Identity:** `scripts/secrets.sh rekey` (no make target on purpose) re-encrypts the vault for a new identity and prints it. Replace the identity in your kit **but keep the old one**: backups taken before the rekey still contain the vault encrypted for it.
- **restic password:** not rotated in place. If it leaks, create a new repository and let the old one age out.
- **Database role passwords:** `make secrets-rotate ROLE=dg_app` (new password into the vault and Postgres over pipes, services restarted).

## Lost the kit?
If the Mac still works: the identity is in the Keychain (Keychain Access → `ca.dollarguru.vault`, show password) and the restic password is in the vault. Write a new kit at once. If the Mac is gone and so is the kit, the backups cannot be decrypted; that is the point of client-side encryption.

# Statement imports and manual accounts

Bring in a bank statement file when an account has no live connection, or as the fallback when a
connection says "Import a statement instead". Nothing reaches your accounts until you review the
preview and commit it. Spec: `docs/specs/M1.2.md` (as built §13).

## 1. Exporting from each bank

| Bank | What to download | Read by |
|---|---|---|
| RBC, chequing | PDF statement (Online Banking › Statements) | template `rbc_chequing@1`, built from your Sep/Oct 2026 statements |
| RBC, credit card | PDF statement | template `rbc_credit_card@1` (**provisional**: built from a description, check the rows) |
| RBC, any account | "Download transactions" CSV | profile `rbc@1` (**provisional**) |
| Scotiabank, bank accounts | Account › Download transactions › CSV | profile `scotiabank@2`, built from your export |
| Scotiabank, credit cards | Same, from the card | profile `scotiabank_card@1`, built from your export |
| Tangerine, chequing | PDF statement | template `tangerine_chequing@1`, built from your statement |
| Tangerine, Mastercard | PDF statement | template `tangerine_credit_card@1`, built from your statement |
| Tangerine | CSV or QFX download | profile `tangerine@1` (**provisional**) or OFX |
| Any bank | OFX / QFX ("Quicken" or "Money") | `ofx@1`; best when offered, it carries the bank's own transaction ids |
| Any other CSV | | the column mapper in the console (§3), saved per layout |
| Any other PDF | | Claude, only if you agree for that file (§4) |

A **provisional** profile shows a warning on the preview. To rebuild one from your own files
without sharing any data, run on your Mac:

```sh
uv run --with pdfplumber python tools/import_sniff.py ~/Downloads/<file>
```

It prints the layout only (digits become 9, letters x). Check nothing identifies you, then paste it
into the project thread.

## 2. Importing

**App:** Money › ⋯ › Import a statement, or share a file from Files or Mail and pick "Open in
DollarGuru" (it waits until the app is unlocked). A file that needs its columns matched up says
"Finish this import in the console"; every later file with that layout imports on the phone.
Settings › Statement imports lists past imports (Undo, or Continue one left at the preview). **Console:** Imports ›
Import a statement. Then on the preview:

1. **Which way are the dates written?** Shown only when every date in the file fits two formats
   (for example 03/04/2026). Pick one; the file is read again.
2. **Accounts in this file:** pick the account each one goes to, or "A new account". A file
   account you mapped once is remembered by its (hashed) account number, so the next file from
   it goes straight to "ready".
3. **Checks:** "pass" means the opening balance plus the rows equals the closing balance (and
   each running balance matches). "fail" names the check and how far off it is; the rows that
   break it are highlighted. You can still commit with "commit anyway".
4. **Commit.** The rows are added like any sync. The same file twice adds nothing (it is refused
   as a duplicate); an overlapping export adds only the new rows; identical rows on one day (two
   coffees) stay two rows.

Imported-only accounts show as out of date after **35 days** without a newer statement.

## 3. The column mapper (console)

A CSV whose layout no profile knows asks you to map columns: Date and Description are required,
then either one signed Amount column or separate money-out / money-in columns. Tick "Money out is
written as positive" for most credit cards. "Remember this mapping" saves it for files with the
same header.

## 4. PDFs no template knows (Claude)

The preview offers "Send this file to Claude". If you agree, that one file goes to Anthropic
(Claude Opus 5.5), which returns the rows; every amount is checked against the numbers printed in
the PDF and anything not found is flagged. These rows are stored as estimates, and you must review
them before commit. Each call's cost is recorded; the household cap is US$5 a month
(`DG_LLM_MONTHLY_CAP_USD`). Turn the offer off with `DG_LLM_EXTRACTION=off` on the API. The
worker needs `anthropic_api_key` in the vault (`make secrets-set NAME=anthropic_api_key`).

### Investment statements and GIC confirmations

Upload them like any other PDF and agree to Claude reading that file. For a TFSA, RRSP, RESP, fund
account or GIC the preview also shows:

- **Activity** of each row. Only money that crosses the account's edge (contribution, withdrawal,
  government grant) becomes a transaction. Purchases, dividends and fees inside it don't.
- **"Paid from outside"** on purchases. Tick it when the statement shows your contribution only as a
  purchase, with no contribution row.
- **Holdings and GIC terms.** Kept with the import when the box stays ticked. They never change a
  balance, and no screen shows them until Phase 2. There is no GIC maturity reminder yet.

Checks: holdings plus cash equal the closing value; units times price match the printed value; a
GIC matures after it is issued; every number is printed in the PDF. A failed check asks you to
commit anyway. A GIC confirmation alone makes a "GICs and bonds" account worth its principal.

## 5. Undo, discard and deleting files

- **Undo** (committed imports): voids the transactions and the statement balance that only this
  import brought in. Rows another file also contains stay. Refused while any of its rows has a
  note, split or transfer link (remove those first) or while a sync of that connection is running.
- **Discard** (not committed): drops the import; the stored file stays until you delete it.
- **Delete the stored file:** removes the encrypted file. Committed transactions stay.

## 6. Manual accounts, balances and transactions

Console › Accounts › "Add a manual account" covers anything no feed reaches (GICs, pensions, a
private loan, cash). On an account's page, "Record a balance" adds a dated snapshot (a second one
for the same day is a correction; both are kept) and "Add a transaction" adds a row that meets
imported or synced rows in duplicate review. "Remove" voids a manual transaction; nothing is
deleted.

## 7. When something goes wrong

| Shown | Meaning | Do |
|---|---|---|
| The import worker is not running | the worker hasn't published its intake key | `make prod-logs SVC=worker`; if it is down, `make prod-up` |
| parse timeout / parse crash | the file stalled or crashed the sandboxed parser | try the bank's CSV or OFX instead; report the bank and file type |
| bad mapping | the saved or chosen columns don't read the file | map again in the console |
| unsafe file | an OFX with a DOCTYPE/ENTITY declaration | download it again from the bank |
| cap reached | this month's Claude budget is spent | wait for next month or raise the cap |
| claude unavailable | no Anthropic key in the vault | `make secrets-set NAME=anthropic_api_key` |

Operators see this month's import counts and Claude spend (totals only) on **Ops › Sync**.

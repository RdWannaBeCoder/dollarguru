# Console static files

- `htmx.min.js`: htmx **2.0.11** (Zero-Clause BSD licence), copied unmodified from the npm
  package `htmx.org@2.0.11` (`dist/htmx.min.js`), whose npm integrity was checked
  (`sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==`).
  A unit test pins the file's SHA-256 (`HTMX_SHA256` in `console_ui/security.py`) and the page
  loads it with a matching `integrity` attribute. To upgrade: fetch the new tarball from
  registry.npmjs.org, check its integrity, replace the file, update both hashes and this note.
- `console.css`: DollarGuru console styles (no build step).
- `passkeys.js`: WebAuthn calls for sign-in, adding a passkey and the operator step-up.

#!/usr/bin/env bash
# INV-10 for the iOS app: no payment, purchase or Apple Pay APIs anywhere under ios/.
# (The Python checker covers the backend; Swift needs a plain text scan.)
set -euo pipefail
cd "$(dirname "$0")/.."
pattern='\b(import StoreKit|import PassKit|PKPayment[A-Za-z]*|ApplePay|SKPayment[A-Za-z]*|Product\.purchase|transferFunds|initiatePayment)\b'
if grep -RInE --include='*.swift' --include='*.yml' --include='*.plist' --include='*.entitlements' "$pattern" ios; then
  echo "INV-10: money-movement or payment API found under ios/ (see above)." >&2
  exit 1
fi
if grep -RInE 'com\.apple\.developer\.(in-app-payments|pass-type-identifiers)' ios; then
  echo "INV-10: payment entitlement found under ios/." >&2
  exit 1
fi
echo "INV-10 iOS check passed."

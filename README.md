# Rafchu

A React/Vite app for Pokémon card search, collections, vendor inventory, deals, expenses, and reporting. Firebase Hosting serves the app; Authentication, Firestore, Storage, and Cloud Functions provide the backend.

## Personal project

- GitHub: `rafchucollects-svg/rafchu_app`
- Firebase / Google Cloud project: `rafchu-tcg-app`
- Deployment account: `rafchucollects@gmail.com`
- Production: https://rafchu-tcg-app.firebaseapp.com

Before pushing or deploying, check `gh auth status` and `firebase login:list`. Use `gh auth switch --user rafchucollects-svg` for this repository. Never use the Supercell GitHub account.

## Rafchu and Iida

The verified Rafchu owner can switch between **Rafchu** and **Iida** above the vendor tools. The same login manages separate stock, checkouts, expenses, taxes, receipts and tills. Iida opens at `/w/iida/vendor/inventory`. Existing Rafchu records keep their original locations.

Open **Vendor → Shop register → Configure Instinct for Rafchu and Iida**, or `/vendor/instinct`. **Create connection token** displays the one-time bearer, MCP server URL and OpenAPI URL. Give those details to your Instinct. Each business request selects one workspace. **Replace token** invalidates the previous credential. **Revoke access** takes effect across both inventories.

## Vendor counter and register

Open **Vendor → Deal calculator** to price a buy-in, photograph a card, confirm its printing, and negotiate a cash purchase or trade. The review shows stock, settlement direction and how the agreed amount is allocated across the incoming copies. **Counter checkout** keeps a basket on the signed-in user's browser and records completed sales in the existing inventory and transaction ledgers. **Stock control** assigns shelf locations, prints QR labels and records physical counts. **Till close** records a dated count for each currency against the transaction log.

**Shop register** provides Rafchu’s separate shop workspace for team tills, sealed products, purchase orders, customer offers, vouchers, reservations, fulfillment, grading, consignment, channels and weekly close. Open the register from the vendor menu or download and extract its Mac launcher. The first launch creates a private, empty register. Its setup and backup instructions are included. [Register guide](register/README.md)

Existing web inventory, prices, photos and business history stay under the original Firebase account. To entrust owned singles to the register, open **Stock transfer**, select the destination register ID and review each EUR ask and acquisition cost. Dispatch archives each complete source row and removes those copies from available web inventory in one transaction. Receive the file in the register, then import its signed receipts into Rafchu. The transfer history supports re-downloading a file. Receiving and sales can be replayed safely. Import the receiving receipt to record the physical register IDs. An unreceived transfer can be cancelled at its destination. Unsold, available copies can also be released back to the web inventory using a signed return file. Existing web consignments continue to use their original agreements.

The register port uses the December 1, 2026 Keep source after its pricing, camera, draft and negotiated-deal fixes. The checksum list identifies the upstream inputs for future comparisons. Rafchu-specific changes include register identity, credentials, per-agreement consignment rates and the inventory handoff. [Source checksums](register/upstream.sha256)

## Development and checks

Use Node 22 and Java 21 (for the Firestore emulator).

```sh
npm ci
npm --prefix functions ci
npm run dev
npm run lint
npm test
npm --prefix functions test
npm run test:rules
npm run build
```

`npm run dev` uses production Firebase unless explicitly configured otherwise. For isolated development, set `VITE_USE_EMULATORS=true` and `VITE_FIREBASE_PROJECT_ID=demo-rafchu-review`, then start the auth, firestore, storage, and functions emulators. Emulator routing includes all four services and HTTP function URLs. Never seed test records into production. On macOS with Homebrew Java, add `/opt/homebrew/opt/openjdk@21/bin` to PATH when starting emulators.

The GitHub workflows run lint, unit tests, backend tests, emulator rules/integration tests, and build before deploying a preview or main to Hosting. Hook-dependency warnings inherited from older screens remain visible; lint errors block deployment.

## Data boundaries

`users`, `collections`, `collector_collections`, and `collector_wishlists` are private owner data. Public pages read allowlisted projections in `public_profiles`, `public_inventories`, and `public_collections`. Functions are their only writers. Marketplace pages are bounded to 12 vendors per request and check live sharing/access before returning records. Wishlist and rating statistics are computed by retry-safe backend projections, without sending individual wishlists to browsers.

Inventory edits use transactions and compare the user's baseline with the latest record. Unrelated changes are preserved; conflicting edits are rejected. Removed cards are retained in the owner's `trash` subcollection and can be restored from Recently deleted. Deals commit their transaction, inventory edits, and pending-deal removal together. Collection cards marked `forTrade` persist in the trade binder.

## Deployment and migration

The public-data migration is additive and restartable. It seeds the verified owner admin record, assigns missing card IDs, and creates public projections. It does not grant vendor access to legacy self-selected vendor profiles.

```sh
node functions/migratePublicData.js --dry-run
firebase deploy --only functions --project rafchu-tcg-app
node functions/migratePublicData.js --apply
node functions/migratePublicData.js --verify
npm run build
firebase deploy --only hosting,firestore:rules,storage --project rafchu-tcg-app
```

For this schema transition, deploy functions before migrating and publish the app/rules only after the migration succeeds. The migration pins its Google Cloud transport to the personal account instead of relying on an unrelated local ADC file. Do not roll back to the old public-read rules; roll forward with a compatible fix if needed. Unrelated archival folders (`temp_restore`, old application copies, mockups) are excluded from current lint/build checks.

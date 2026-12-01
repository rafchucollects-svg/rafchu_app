# Rafchu Register

Rafchu Register runs on this computer using Python 3.9 or later and SQLite. On a Mac, extract the download and open **Start Rafchu Register.command**. From Terminal in this folder, run `python3 -B server.py --open`. The register listens at http://127.0.0.1:8775. Keep the process running while using it.

Create an owner login on the first visit. Use Team to create staff or manager logins. Settings and business records belong to this Rafchu installation. On macOS, the register database lives in `~/Library/Application Support/Rafchu Register/register.sqlite3`. On Linux the default is `~/.local/share/rafchu-register/register.sqlite3`. Extracting a new application folder preserves that database. Set `RAFCHU_REGISTER_DATA_DIR` before launch to choose a different location.

## Stock and sales

In **Receive Rafchu stock**, copy the register ID. In the Rafchu app, open **Stock transfer**, enter that ID and export the selected copies. Open the resulting JSON file in the register to receive them. Keep transfer files private. To reverse an unreceived transfer, cancel it at this register and import the cancellation proof into Stock transfer. The register keeps an independent ledger for the copies entrusted to it. For copies already received, open the return panel to release available unsold copies, then import the signed return file in the web app. Return individual unsold copies using **Return unsold stock** and import their return file in the Rafchu app. Export their sales from this same screen and import them in the Rafchu app.

Use Find stock to look up individual copies, receive supplier lots, print labels or send stock for grading. Store products manages sealed packages and purchase orders. Open a till shift for cash transactions. Checkout supports multiple items and tenders. Pickups, Order fulfillment, Stock control and Shelf tags track physical operations. Finance and Activity & accounting provide stock valuation, journals, tax classifications, deposits and closing reports in euros. Store credit and Consignments track outstanding liabilities. Enter the owner's agreed percentage for each consignment.

## Iida’s companion

Use **Start Iida Register.command** to open Iida’s counter on local port 8776. Rafchu’s counter uses port 8775. The two processes read the same Rafchu owner login and keep separate ledgers, transfer IDs and integrations. Select the corresponding tab in the main app when exporting or importing stock.

A shared Iida installation can use `iida_register:create_app()` on its own HTTPS host. Set `IIDA_REGISTER_OWNER_DB` to the Rafchu owner database and `IIDA_REGISTER_DB` to a separate persistent file for Iida. Use the prefix `IIDA_REGISTER_` for her origin and integrations.

## Integrations

The bundled Pokémon catalog works locally. The standard background worker refreshes the public Cardmarket guide while the register runs. Cloud artwork recognition, licensed prices, order channels, mail, assistants and physical shelf-tag writers need their own configured services. Use `--no-worker` for offline use. The desktop address is reachable only from this computer. Use a shared installation for staff phones, assistants or public customer offers.

- Set `RAFCHU_REGISTER_RAPIDAPI_KEY` to enable TCGGO, or use `python3 -B keep_secrets.py` for this register's macOS Keychain entry.
- Local stdio assistants can use a scoped token from **AI assistants** and the downloadable adapter. See BOT_CLIENTS.md.
- Channel credentials belong in the explicit `RAFCHU_REGISTER_CHANNELS_FILE` configuration. Enable outbound channels only after configuring your account and verifying the mapping. Shared HTTPS hosting makes this register reachable for external order webhooks and remote customers.
- Hardware shelf tags default to print/preview. Optional dependencies are listed in requirements-picksmart.txt. For Vertex recognition, install google-auth[requests] and Pillow in a separate Python environment, set `RAFCHU_REGISTER_ART_AI_PROJECT` and point `RAFCHU_REGISTER_ART_AI_CREDENTIALS` to a private service-account JSON file authorized for that project. An enabled scanner defaults to 1,000 photo attempts per UTC day. Set `RAFCHU_REGISTER_PHOTO_SCAN_DAILY_LIMIT` to change it. Mail delivery requires `RAFCHU_REGISTER_RESEND_API_KEY` and `RAFCHU_REGISTER_OFFER_EMAIL_FROM`.

## One shared HTTPS register

Use one persistent Unix host with a local disk, Python 3.10+ and a domain you control. Keep the web service and its worker on the same host and point both at the same SQLite database. Put the ZIP contents in a private application directory and create a private writable data directory for the service user. To move a desktop register, stop desktop writes and restore its verified backup onto the host. A restored register keeps its original ID, staff and transferred stock.

For a new database, set the following values in the service user's environment and create the owner in an interactive terminal on the host. Replace the sample path and hostname with your own.

```sh
export RAFCHU_REGISTER_DB=/var/lib/rafchu/register.sqlite3
export RAFCHU_REGISTER_ORIGIN=https://register.example.com
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-server.txt
.venv/bin/python shared_store.py setup-owner
```

Run the following as separate supervised services with those environment variables. Configure them to restart after a reboot. The web service permits personal logins after the operator has created or restored the first owner. Use **Team** to add staff.

```sh
.venv/bin/gunicorn --bind 127.0.0.1:8775 --workers 1 --threads 4 --timeout 120 'shared_store:create_app()'
.venv/bin/python shared_store.py worker
```

Serve the domain over HTTPS and forward requests to the loopback web process with the original Host header intact. For Caddy, the site configuration can be:

```
register.example.com {
    reverse_proxy 127.0.0.1:8775
}
```

Check the shared HTTPS address in a browser, sign in, and verify the register ID before transferring stock. Enter that origin under **Shop register → Shared register address** in Rafchu on each device. The public customer intake is at `/sell-trade`. Configure the relevant mail sender, research and channel credentials on this installation for delivery and live channel operations. Hardware writes require a supported local Bluetooth radio and the optional Picksmart dependency on the machine that runs the worker. Print/preview works without physical tags. Run daily backups of the persistent data directory.

## Back up and restore

Run `python3 -B maintenance.py backup /path/to/private-backups` to create a consistent SQLite copy and checksum manifest. It includes the event journal, register ID, stock-transfer records and users. Restoring requires a fresh sign-in. Store the files privately. External channel credential files, Keychain entries and downloaded transfer proofs need separate secure copies.

Run `python3 -B maintenance.py restore /path/to/manifest.json /path/to/restored.sqlite3` with a new filename in an existing directory. To use a recovered database, stop the register, then run `RAFCHU_REGISTER_DB=/path/to/restored.sqlite3 python3 -B server.py --open`. Confirm the register ID and latest receipts before continuing. Recovery to an older checkpoint may require reconciling later stock, sales or cancellations with the Rafchu app.

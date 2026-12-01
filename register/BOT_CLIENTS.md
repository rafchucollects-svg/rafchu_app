# Connect an agent to Rafchu Register

Instinct, Dots and Grokbot can each have a named credential with its own permissions. Pick the interface the particular client supports. A hosted service can import the OpenAPI document or make ordinary HTTPS requests. An assistant host that can launch local MCP servers can discover the same operations as tools. A script on the shop computer can call them through the bundled command-line adapter. The shop’s HTTP register is the source of inventory, prices and audit events for all three.

## Connect a personal assistant

1. Sign in to the register as an owner and open **Management → AI assistants**. Choose the assistant's name and the jobs it should do. The default **Look up inventory** task is read-only. Select **Read stock movements**, **Research purchase quotes**, **Open purchase quotes**, **Update asking prices** or **Receive stock** to grant those jobs too.
2. Create the credential. In the assistant's connection settings, save the token as a secret. Rafchu Register shows the full token once. For an HTTP client, copy the OpenAPI address from the setup page and select bearer authentication. For a local MCP client, use the adapter settings below.
3. Ask the assistant to run `get_capabilities` or send `GET /api/v1/capabilities` with its bearer token. Then check the connection on **AI assistants**. The returned client ID and scopes identify the credential it used. This check leaves inventory and prices unchanged.

Create a separate connection for each assistant. Return to **AI assistants** to finish a pending setup, rotate a lost token or revoke access. Rotating invalidates the old token and requires a new connection check. Existing purchase quote credentials keep their original quote permissions.

## Instinct business writes

The owner can explicitly enable **Instinct · Write business records** when issuing the named `assistant:instinct` connection. Its `list_business_actions` tool lists the same ledger actions used by the counter. Submit the action name, the regular counter payload and an idempotency key through `post_business_action`. Stock, negotiated sales, buy-ins, till shifts, counts and accounting use the register’s normal validation and record **Instinct** as their actor. The register credential and the native Rafchu app connection are provisioned independently.

## Issue a credential from the command line

From the project directory on the register host, run this example for a pricing-only client. The private token file must be a new file. Use a distinct client ID and token file for each service. With the standard local launcher, the server reads the corresponding credential registry automatically. On a hosted register, pass its database path through `RAFCHU_REGISTER_DB`, or set `RAFCHU_REGISTER_AGENT_CLIENTS_FILE` to the same private absolute registry path for both the service and this command.

```sh
mkdir -p -m 700 data
python3 -B bot_api.py issue instinct --scope pricing:read --scope pricing:submit --token-file data/instinct.token
```

Give only that token to the intended client using its secret settings. `inventory:read` permits inventory search and copy lookup. `events:read` permits reading stock changes. `inventory:receive` permits posting a physical receipt. Include additional granted scopes as repeated `--scope` options. To change permissions or rotate a token, repeat the issue command with the complete desired scope set, `--replace` and a new token filename. To revoke immediately, run `python3 -B bot_api.py revoke instinct`.

## Choose a client connection

When calling `receive_copy`, send `stock_class` with `used`, `new` or `consigned`. Consignments require `consignor_ref`, `agreement_ref`, zero cost, and the agreed `owner_bps` from 0 to 10,000 (8,250 means 82.5%).


**Hosted HTTP client.** Import `https://YOUR-STORE/api/v1/openapi.json` in a client that supports OpenAPI, or use the documented paths directly. Configure HTTP bearer authentication with the client’s own token. Call `GET /api/v1/capabilities` first to confirm the store recognised the client and to read its allowed routes. Supply an `Idempotency-Key` header for writes. Ticket edits accept a revision alone and support the header for exact replay after a timeout. The hosted service must be able to reach the shop’s shared HTTPS address. [OpenAPI document](static/openapi.json) · [Shared register setup](README.md#one-shared-https-register)

**Command-line client.** Use the stock Python interpreter on the machine running the script. The token file can also be supplied through an inherited `RAFCHU_REGISTER_AGENT_TOKEN` secret instead of a file. The adapter prints the store response as JSON and returns a nonzero exit status on failure.

```sh
export RAFCHU_REGISTER_AGENT_URL='http://127.0.0.1:8775'
export RAFCHU_REGISTER_AGENT_TOKEN_FILE="$PWD/data/instinct.token"
python3 -B keep_mcp.py --call get_capabilities
python3 -B keep_mcp.py --describe submit_listing_observation
printf '%s' '{"limit":10}' | python3 -B keep_mcp.py --call list_pricing_targets
```

**MCP client.** In the connection setup, expand **Using a local MCP assistant?** and select **Download MCP adapter**. Extract the ZIP on the machine that runs the assistant, open a terminal in the extracted folder, and install the SDK with Python 3.11 or later. The command-line client can run from the same folder with the standard library.

```sh
python3.12 -m venv data/agent-venv
data/agent-venv/bin/python -m pip install -r requirements-agents.txt
```

In a host that supports local stdio MCP, specify the interpreter, adapter and environment variables. Replace the sample paths and use the token assigned to that client. If the host uses a different settings format, use the same command, arguments and environment in its MCP server settings. The tool list reflects the scopes on this credential. [Official MCP Python SDK](https://py.sdk.modelcontextprotocol.io/)

```json
{
  "mcpServers": {
    "rafchu-register": {
      "command": "/absolute/path/to/Rafchu Register/data/agent-venv/bin/python",
      "args": ["-B", "/absolute/path/to/Rafchu Register/keep_mcp.py"],
      "env": {
        "RAFCHU_REGISTER_AGENT_URL": "https://inventory.example.com",
        "RAFCHU_REGISTER_AGENT_TOKEN_FILE": "/private/client-secrets/instinct.token"
      }
    }
  }
}
```

## Typical agent jobs

Inventory reads and change records include `service_id` for cards away for grading or repair. Use `online_available` when synchronizing quantities. It stays false until the copy returns and any required review of changed listing details is complete. The change feed identifies dispatch, return and listing approval as `service.sent`, `service.returned` and `service.listings_reviewed`, all under the original copy ID.

| Job | Operations | Behaviour |
| --- | --- | --- |
| Look up a copy | `search_inventory`, `get_copy` | Search by card details, follow the returned serial, and keep the physical copy ID in the client. |
| Keep a local inventory view current | `search_inventory`, `list_changes` | Save the first search page’s `as_of_event`. Page through all inventory using `next_after`. Replay changes from that first event, applying snapshots by copy ID. Checkpoint each returned `next_after` only after persisting its page. |
| Post a delivery | `receive_copy` | Submit one physical copy and its supplier/invoice reference, location, acquisition cost and asking price in EUR cents. Use one durable idempotency key per received unit. A retry after a timeout reuses the exact arguments. |
| Update raw asking prices | `list_pricing_targets`, `submit_listing_observation` | A manager chooses **Lowest matching Cardmarket listing** in the copy’s pricing controls. The agent reads its price targets, obtains current offers from its authorised listing source, and submits the offers it actually observed. |

For an MCP or CLI write, pass `{"idempotency_key":"your-stable-command-id","body":{…}}`. A direct HTTP client sends the contents of `body` as its JSON request and the key as its header. Generate the key when the client first records the work. A different observation or a different physical copy needs its own key.

### Lowest listed on Cardmarket

1. Page through `list_pricing_targets`. Each target is a physical copy with an edition, language, finish, condition, product ID and mapping revision. Open its `product_url` through the service’s authorised data source.
2. Submit observed active listings for the exact product, including article and seller identification, listing URLs, item-only prices in whole EUR cents, the genuine observation timestamp and the attributes actually shown on each listing. Supply the seller ID or the public merchant handle. If the offer lacks a numeric seller ID or the store’s seller ID is unconfigured, supply `own_listing` from an actual identity check. Skip offers whose ownership you cannot establish. The register also checks its bound articles and configured seller identity. Keep the target’s mapping revision with the request so a remapped printing can be caught.
3. Read the result. `applied` includes the selected price and evidence reference. `queued_for_review` leaves the quote with the manager when the configured policy calls for review. A conflict from a changed copy, mapping, or old observation requires refreshing the target before making a new observation. If there are no comparable listings, leave the price alone. The recorded minimum is limited to the eligible listings your source supplied.

The receipt or pricing event records the authenticated client identity. The physical-copy record, price floor and change controls continue to apply whichever client sent the request. Each service needs its own authorised way to obtain marketplace listing evidence.

This sample shows the shape of a single MCP or CLI submission. The identifiers, offer and timestamp are illustrative. In a real run, obtain the target's ID and revision from the register and populate the offer from the observed listing.

```json
{
  "idempotency_key": "quote-run-427-copy-1",
  "body": {
    "card_id": "TK-0123456789ABCDEF",
    "cardmarket_id": "725303",
    "mapping_revision": 17,
    "observed_at": "2026-11-26T10:15:00Z",
    "currency": "EUR",
    "offers": [{
      "article_id": "8123456",
      "seller_id": "123456",
      "own_listing": false,
      "price_cents": 6150,
      "language": "English",
      "condition": "NM",
      "finish": "Holo",
      "variant": "Holo · Standard",
      "listing_url": "https://www.cardmarket.com/en/Pokemon/Products?idProduct=725303#article8123456"
    }]
  }
}
```

## Create shop tickets from a group chat

Rafchu can open **Management → AI assistants**, select the personal connection used by Instinct or another project manager, and choose **Allow creating shop tickets**. The existing token gains `tickets:create`. For a new connection, select **Create shop tickets** as its task. Refresh the OpenAPI import or update the downloaded MCP adapter. Run `get_capabilities` with the assistant's credential and check that it lists `POST /api/v1/founder-tickets`.

Choose **Copy group chat instructions** and add them to the assistant's instructions in the external chat environment. The assistant uses its own access to the discussion to recognize commitments. It sends Rafchu Register a short action title, the agreed assignees and any details needed to carry it out. If ownership is unclear, it can ask in chat.

For example, if both founders agree to compare two venues, the assistant can make one `create_founder_ticket` call with these arguments.

```json
{
  "idempotency_key": "founders-17.message-832.action-1",
  "body": {
    "title": "Compare the two card show venues",
    "assignees": ["rafchu", "team"],
    "description": "Compare table fees and available dates before we book."
  }
}
```

Use one call per distinct to-do. A solo assignment contains just one of the two handles. Direct HTTP clients send the inner object as JSON and put the key in the `Idempotency-Key` header. Save a stable key for each action and reuse the key and body after a timeout. After a successful response, the assistant can share the ticket number and returned `url` in chat.

### Find and update an existing ticket

Under **Management → AI assistants**, open the connection and enable **Allow reading shop tickets** and **Allow editing shop tickets** to give its existing token `tickets:read` and `tickets:update`. These permissions can be granted independently. Refresh the assistant’s OpenAPI import or local MCP adapter and use **Copy group chat instructions** for the updated workflow.

| Operation | Scope | Use |
| --- | --- | --- |
| `GET /api/v1/founder-tickets` · `list_founder_tickets` | `tickets:read` | Search the shared board, including tickets another assistant filed. Use `q` for words from the task, `assignee=rafchu` or `team`, and optionally `status`. The response includes `tickets` and `next_before`. Pass that value as `before` with the same filters for the next page. |
| `GET /api/v1/founder-tickets/{id}` · `get_founder_ticket` | `tickets:read` | Read the latest title, description, assignees, status and revision. |
| `PATCH /api/v1/founder-tickets/{id}` · `update_founder_ticket` | `tickets:update` | Send the current `revision` and the fields that changed. Provide the full desired `assignees` array when changing owners. Valid statuses are `todo`, `in_progress` and `done`. The response includes the saved ticket and its URL. |

Search before creating. If the founders are discussing an existing commitment, fetch that ticket by ID. For example, if ticket 42 has revision 3 and Shop team has started the work, send `{"revision":3,"assignees":["team"],"status":"in_progress"}` to `PATCH /api/v1/founder-tickets/42`. On a revision conflict (HTTP 409), read the latest version and reconcile the requested change. A PATCH can include an `Idempotency-Key` to recover the original result when a response is lost.

Rafchu and Shop team (signed in as **Shop team**) can follow a ticket link or open **Management → Shop tickets**. Open includes all to-do and in-progress tickets. The dashboard highlights open tickets untouched for seven days and categorizes tickets from their title and description.

## Price cards from an Instinct chat

In **Management → AI assistants**, open Instinct's personal connection and choose **Allow opening purchase quotes**. Its saved token gains `buyins:create`. For a new connection, select **Open purchase quotes** during setup. Select **Research purchase quotes** too if Instinct will submit live listing or sale evidence. Refresh the imported OpenAPI document or update the downloaded MCP adapter, then run `get_capabilities` to verify access.

Send Instinct a clear photo with the condition and quantity of each card, for example “Both are English Near Mint, one of each. What can I offer in cash or store credit?” Instinct handles the photo in chat and sends the identified printings to Rafchu Register.

1. Use `search_buy_in_printings` or `GET /api/v1/buy-ins/printings` to find the exact name, set, collector number and language. Include the fraction if visible. Compare the finish and edition with the physical card. Ask for a close-up or confirmation if the printing, quantity or condition is unclear.
2. Call `open_buy_in_quote` or `POST /api/v1/buy-ins/quotes` once for each distinct printing, finish, edition and condition. Use the catalog result's `id` as `catalog_id` and copy its canonical `name`, `number`, `set_name` and `language`. Supply `kind`, `finish` and the raw card's `condition` or the slab's `grading_company` and `grade`. For an identified raw printing without a known Cardmarket product ID, set `kind` to `raw` and omit `cardmarket_id`. Save a stable idempotency key per quote.
3. For a fresh listing or sales check, send `submit_buy_in_observation` with the returned `quote_id` and a separate idempotency key. Use `get_buy_in_quote` or `GET /api/v1/buy-ins/quotes/{quote_id}` for the latest evidence and offers. This lookup accepts quotes opened by the same client.
4. Report `offer.cash_cents` and `offer.credit_cents` as separate EUR choices per copy. For the collection, call `get_buy_in_quote_totals` or `POST /api/v1/buy-ins/quote-totals` with `lines` containing each `quote_id` and its confirmed `quantity`. The register rounds each per-copy offer, multiplies by quantity and sums the lines. When `complete` is true, quote the returned `cash_cents` and `credit_cents`. Otherwise, label `priced_cash_cents` and `priced_credit_cents` as subtotals and identify the cards in `unpriced_quote_ids`. Open a fresh quote with a new key after expiry.

## Research cards in a purchase deal

Adding or editing a printing in **Workspace → Price checker** opens a time-limited research request. In **Management → AI assistants**, an owner can select **Research purchase quotes** for Instinct or another named assistant. It grants `buyins:read` and `buyins:submit`. Save its credential in the service’s secret settings and verify the connection.

**Ask AI Assitant** groups the operator’s current quotes under a dedicated URL. Any active managed or file-configured client with both purchase-research scopes can receive a request addressed to its full connection ID. The counter automatically selects a sole eligible connection and lets staff choose when several are available. To enable direct notification, save that workflow’s HTTPS receiver URL and its optional receiver bearer token under **AI assistants → Price checker requests**. The workflow also needs the register’s reachable origin and its own store credential to read the page and return observations.

On a click, the register sends the receiver a JSON POST with `event: "price_checker.research_requested"`, `request_id`, `page_url`, `request_url` and a `message` describing the job. Acknowledge acceptance with a 2xx response. Deduplicate deliveries by the `Idempotency-Key` header, which contains the request ID. Open `request_url` (or use the MCP tool `get_buy_in_request`) with the selected assistant’s store credential to retrieve the saved printings and their quote IDs. The same bearer works at `page_url`; the initiating operator can open that address in a signed-in browser.

The polling endpoint below also returns outstanding addressed quotes, including ones checked before the explicit request. Their `request_id`, `requested_at` and URLs identify the batch. Check each pending printing afresh and use a separate submission key per observation. The page counts each matching observation from the selected assistant received since the request, including a completed check that found no comparable listings.

1. For counter requests addressed to your connection, call `GET /api/v1/buy-ins/pending?requested_only=true` or `list_pending_buy_ins({"requested_only":true})`. Keep the filter on each page and follow `next_after_id` until it is null. Start the next cycle from page one. Wait for the longer of `poll_after_seconds` (currently 10) and the interval your host supports. Instinct checks every five minutes. Back off on rate limits or transient failures. Stop work on expired quotes. Omitting the filter returns the original shared purchase-research feed.
2. Read the request’s `research_source` and inspect the source using your authorized access. For `cardmarket`, compare current raw offers for the product, printing, edition, language, finish and condition. For `cardladder`, compare completed individual-card sales for the exact printing, language, edition, grader and grade.
3. Return the sample through `submit_buy_in_observation` or `POST /api/v1/buy-ins/observations` with a stable `Idempotency-Key`, the request’s `quote_id` and the actual `observed_at` time. After a successful source check with no matches, send an empty sample. If access fails, leave the request pending. The operator’s open deal picks up the observation on its next refresh.

For Cardmarket observations, set `currency` to `EUR` and send `offers` using the article structure above. Supply the EUR item price excluding shipping, public listing URL, article ID and seller identity. If the queued printing has no product ID, send the discovered `cardmarket_id` and `matched_printing`. Report the source’s card name, set, collector number, language, finish and variant in that object using the queue’s field names. Use null for an unqualified variant.

Customer offers carry a `tcgplayer_lookup` field. Check current Cardmarket listings for the reported grade first. When none qualify, check TCGplayer for the queued printing and comparison tier. The register uses these shop comparisons across the two grading scales. [Cardmarket condition guide](https://help.cardmarket.com/en/CardCondition) · [TCGplayer condition guide](https://help.tcgplayer.com/hc/en-us/articles/221430307-Card-Conditioning-Overview)

| Reported Cardmarket condition | TCGplayer comparison |
| --- | --- |
| Mint (MT) | Cardmarket only |
| Near Mint (NM) | Near Mint |
| Excellent (EX) | Lightly Played |
| Good (GD) or Light Played (LP) | Moderately Played |
| Played (PL) | Heavily Played |
| Poor (PO) | Damaged |

Include a `tcgplayer_sample` beside the Cardmarket `offers` array in the same observation. Record the product ID, independently matched printing, and each listing's condition, edition, seller and USD item price. The register checks the source product against its API mapping when available and converts the lowest matching item price to EUR. A dated rate in the sample covers cards for which the register has no captured ECB rate. This example shows the nested sample for an Excellent English copy.

```json
{
  "product_id": "654",
  "matched_printing": {"name":"Charizard","set_name":"Base Set","number":"4","language":"English","finish":"Holo","variant":"Unlimited"},
  "currency": "USD",
  "fx": {"source":"European Central Bank","as_of":"2026-11-27","usd_per_eur":"1.12"},
  "offers": [{"listing_id":"12345","seller_name":"Example Shop","condition":"Lightly Played","price_cents":9000,
              "language":"English","finish":"Holo","variant":"Unlimited","own_listing":false}]
}
```

An assigned assistant's completed check unlocks each customer line. The shop uses the lowest eligible Cardmarket listing, followed by the mapped-condition TCGplayer listing, the condition-labelled Cardmarket API low, then the existing edition-level TCGplayer Market Price for Near Mint only. A line without an eligible price goes to shop review.

For Card Ladder observations, send the exact `cardladder_id` and a `sales` array. Supply `matched_printing` when the queued printing has no Card Ladder ID. The register uses up to five distinct recent sales from the current sample and connected feed within the last 90 days. A non-EUR sale also needs its documented `eur_per_unit` and `fx_source`. The example below shows the request shape with illustrative identifiers and dates.

```json
{
  "quote_id": "BQ-EXAMPLE",
  "observed_at": "2026-11-24T15:10:00Z",
  "cardladder_id": "example-printing-en",
  "matched_printing": {
    "name": "Charizard", "set_name": "Base Set", "number": "4",
    "language": "English", "finish": "Holo", "variant": "Unlimited"
  },
  "sales": [{
    "cardladder_id": "example-printing-en", "grading_company": "PSA", "grade": "9",
    "sale_id": "example-sale-001", "sold_at": "2026-11-23T12:15:00Z",
    "amount": "295.00", "currency": "EUR"
  }]
}
```

Configure the polling worker in the service that will run it. Standalone workers may use the HTTPS API or the MCP tools. Keep marketplace credentials in the permitted source integration. [Cardmarket access terms](https://help.cardmarket.com/en/cardmarket-api) · [Card Ladder feed format](README.md#integrations)

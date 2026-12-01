"""Small, version-pinned Shopify Admin client for explicitly mapped physical inventory."""
import hashlib
import json
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from integrations import IntegrationError

API_VERSION = '2026-10'
_MAX_RESPONSE = 4 * 1024 * 1024
_TOKEN_CACHE = {}
_TOKEN_LOCK = threading.Lock()


def shop_domain(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.myshopify\.com', value):
        raise IntegrationError('Use the permanent lowercase myshopify.com shop domain.')
    return value


def gid_number(value, kind):
    if type(value) is int:
        value = str(value)
    if isinstance(value, str):
        raw = value.removeprefix(f'gid://shopify/{kind}/')
        if re.fullmatch(r'[1-9][0-9]{0,18}', raw) and int(raw) <= 2**63 - 1:
            return int(raw)
    raise IntegrationError(f'Expected a Shopify {kind} ID.')


def gid(value, kind):
    return f'gid://shopify/{kind}/{gid_number(value, kind)}'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(url, headers, body):
    request = Request(url, method='POST', headers=headers, data=body)
    try:
        with build_opener(NoRedirect()).open(request, timeout=8) as response:
            data = response.read(_MAX_RESPONSE + 1)
            version = response.headers.get('X-Shopify-API-Version')
    except HTTPError as exc:
        status = 503 if exc.code == 429 or exc.code >= 500 else 502
        if exc.code in (401,403):
            raise IntegrationError('Shopify denied this app. Check its server credentials and scopes.', 503) from None
        raise IntegrationError(f'Shopify returned HTTP {exc.code}.', status) from None
    except (OSError, URLError):
        raise IntegrationError('Shopify could not be reached.', 503) from None
    if len(data) > _MAX_RESPONSE:
        raise IntegrationError('The Shopify response exceeded the supported page size.', 502)
    try:
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            raise ValueError
    except (ValueError, UnicodeError, RecursionError):
        raise IntegrationError('Shopify returned an unreadable response.', 502) from None
    return parsed, version


def _printable(value):
    return isinstance(value, str) and 0 < len(value) <= 4096 and value.isascii() and value.isprintable()


def validate_config(config):
    shop_domain(config.get('shop'))
    token, client_id = config.get('admin_token'), config.get('client_id')
    if bool(token) == bool(client_id) or not _printable(token or client_id) or not _printable(config.get('inbound_secret')):
        raise IntegrationError('Configure the Shopify app secret and one server authentication method.')


def _token(config):
    if config.get('admin_token'):
        return config['admin_token']
    shop, client_id = config['shop'], config['client_id']
    cached_key = (shop, client_id, hashlib.sha256(config['inbound_secret'].encode()).digest())
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(cached_key)
        if cached and time.monotonic() < cached[1]:
            return cached[0]
        data, _ = _post(f'https://{shop}/admin/oauth/access_token',
                        {'Content-Type':'application/x-www-form-urlencoded','Accept':'application/json'},
                        urlencode({'client_id':client_id, 'client_secret':config['inbound_secret'],
                                   'grant_type':'client_credentials'}).encode('ascii'))
        value, ttl = data.get('access_token'), data.get('expires_in')
        if not _printable(value) or type(ttl) is not int or ttl <= 0:
            raise IntegrationError('Shopify did not issue an app access token.', 503)
        _TOKEN_CACHE[cached_key] = (value, time.monotonic() + max(0, min(ttl,86400) - 60))
        return value


_BINDING_QUERY = """
query KeepPhysicalVariant($variant: ID!) {
  shop { myshopifyDomain currencyCode }
  productVariant(id:$variant) {
    id sku displayName inventoryPolicy
    inventoryItem {
      id tracked
      inventoryLevels(first:100) {
        pageInfo { hasNextPage }
        nodes { location { id name isActive } quantities(names:["available","committed","on_hand"]) { name quantity } }
      }
    }
  }
}"""

_SET_QUANTITY = """
mutation KeepSetPhysicalQuantity($input:InventorySetQuantitiesInput!,$key:String!) {
  inventorySetQuantities(input:$input) @idempotent(key:$key) {
    inventoryAdjustmentGroup { referenceDocumentUri changes { name quantityAfterChange } }
    userErrors { code }
  }
}"""

_ORDER_QUERY = """
query KeepOrder($id:ID!, $after:String) {
  shop { myshopifyDomain currencyCode }
  order(id:$id) {
    id createdAt updatedAt cancelledAt test displayFinancialStatus displayFulfillmentStatus taxesIncluded refunds(first:1) { id }
    shippingLines(first:20) {
      pageInfo { hasNextPage }
      nodes {
        isRemoved currentDiscountedPriceSet { presentmentMoney { amount currencyCode } }
        taxLines { priceSet { presentmentMoney { amount currencyCode } } }
      }
    }
    lineItems(first:50,after:$after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id sku quantity currentQuantity
        variant { id inventoryItem { id } }
        priceAfterAllDiscountsBeforeTaxesSet { shopMoney { amount currencyCode } }
        taxLines { priceSet { shopMoney { amount currencyCode } } }
        duties { id }
      }
    }
  }
}"""


class Client:
    def __init__(self, config):
        validate_config(config)
        self.config = config
        self.shop = config['shop']

    def query(self, document, variables):
        body = json.dumps({'query':document,'variables':variables},separators=(',',':')).encode()
        data, version = _post(f'https://{self.shop}/admin/api/{API_VERSION}/graphql.json',
                              {'X-Shopify-Access-Token':_token(self.config),'Content-Type':'application/json',
                               'Accept':'application/json','User-Agent':'Rafchu-Register-Inventory/1'}, body)
        if version != API_VERSION:
            raise IntegrationError(f'Shopify did not acknowledge API version {API_VERSION}.', 503)
        if data.get('errors'):
            raise IntegrationError('Shopify could not complete the Admin API operation. Check its scopes and activity.', 503)
        result = data.get('data')
        if not isinstance(result, dict):
            raise IntegrationError('Shopify returned an incomplete Admin response.', 502)
        return result

    def _check_shop(self, data):
        shop = data.get('shop')
        if not isinstance(shop,dict) or shop.get('myshopifyDomain') != self.shop or shop.get('currencyCode') != 'EUR':
            raise IntegrationError('The Shopify response must identify the configured EUR shop.', 409)

    def variant(self, variant_id, location_id):
        variant_id = gid(variant_id, 'ProductVariant')
        location_id = gid(location_id, 'Location')
        data = self.query(_BINDING_QUERY, {'variant':variant_id})
        self._check_shop(data)
        variant = data.get('productVariant')
        if not isinstance(variant, dict) or variant.get('id') != variant_id:
            raise IntegrationError('Shopify could not find that product variant.', 409)
        item = variant.get('inventoryItem')
        if not isinstance(item,dict) or not item.get('id') or item.get('tracked') is not True or variant.get('inventoryPolicy') != 'DENY':
            raise IntegrationError('Enable inventory tracking and disable overselling for this Shopify variant.', 409)
        item_id = gid(item['id'], 'InventoryItem')
        levels = item.get('inventoryLevels')
        if (not isinstance(levels,dict) or not isinstance(levels.get('pageInfo'),dict)
                or levels['pageInfo'].get('hasNextPage') is not False or not isinstance(levels.get('nodes'),list)):
            raise IntegrationError('Shopify did not provide a complete location inventory for this physical copy.', 409)
        chosen = None
        for level in levels['nodes']:
            if not isinstance(level,dict) or not isinstance(level.get('location'),dict) or not isinstance(level.get('quantities'),list):
                raise IntegrationError('Shopify returned an invalid inventory level.', 502)
            quantities = {row.get('name'):row.get('quantity') for row in level['quantities'] if isinstance(row,dict)}
            if any(type(quantities.get(k)) is not int for k in ('available','committed','on_hand')):
                raise IntegrationError('Shopify returned incomplete inventory quantities.', 502)
            if any(v < 0 or v > 1 for v in (quantities['available'],quantities['committed'],quantities['on_hand'])):
                raise IntegrationError('Reconcile this Shopify variant. A physical copy can have at most one unit.', 409)
            if quantities['available'] + quantities['committed'] > quantities['on_hand']:
                raise IntegrationError('Reconcile inconsistent Shopify quantities for this copy.',409)
            loc = level['location']
            if loc.get('id') == location_id and loc.get('isActive') is True:
                if chosen is not None:
                    raise IntegrationError('Shopify returned duplicate levels for this location.',502)
                chosen = dict(quantities, location_id=location_id, location_name=loc.get('name',''))
            elif any(quantities.values()):
                raise IntegrationError('Another Shopify location holds stock for this single-copy variant.', 409)
        if chosen is None:
            raise IntegrationError('This variant has no active inventory level at the chosen Shopify location.', 409)
        return dict(chosen, variant_id=variant_id, inventory_item_id=item_id, sku=variant.get('sku'),
                    title=variant.get('displayName') or variant_id)

    def set_available(self, mapping, before, after, operation_key, reference):
        if (before,after) not in ((0,1),(1,0)):
            raise IntegrationError('Only reviewed one-copy Shopify stock changes are supported.', 409)
        request = {'name':'available','reason':'correction','referenceDocumentUri':reference,
                   'quantities':[{'inventoryItemId':mapping['inventory_item_id'],'locationId':mapping['location_id'],
                                  'changeFromQuantity':before,'quantity':after}]}
        data = self.query(_SET_QUANTITY, {'input':request,'key':operation_key})
        result = data.get('inventorySetQuantities')
        if not isinstance(result,dict) or not isinstance(result.get('userErrors'),list):
            raise IntegrationError('Shopify did not acknowledge the inventory operation.', 502)
        if result['userErrors']:
            raise IntegrationError('Shopify refused the quantity change. Review the current location inventory.',409)
        group = result.get('inventoryAdjustmentGroup')
        if (not isinstance(group,dict) or group.get('referenceDocumentUri') != reference
                or not any(isinstance(change,dict) and change.get('name') == 'available'
                           and type(change.get('quantityAfterChange')) is int and change['quantityAfterChange'] == after
                           for change in (group.get('changes') or []))):
            raise IntegrationError('Shopify did not confirm the new available quantity.', 502)

    def order(self, order_id):
        order_gid = gid(order_id,'Order')
        cursor, signature = None, None
        seen, lines = set(), []
        while True:
            data = self.query(_ORDER_QUERY, {'id':order_gid,'after':cursor})
            self._check_shop(data)
            order = data.get('order')
            if not isinstance(order,dict) or order.get('id') != order_gid:
                raise IntegrationError('Shopify did not return the requested order. Check access to its order history.', 409)
            items = order.get('lineItems')
            if not isinstance(items,dict) or not isinstance(items.get('nodes'),list) or not isinstance(items.get('pageInfo'),dict):
                raise IntegrationError('Shopify returned an incomplete order page.', 502)
            header = {k:v for k,v in order.items() if k != 'lineItems'}
            if signature is not None and header != signature:
                raise IntegrationError('The Shopify order changed during download. Retry the current order.', 503)
            signature = header
            lines.extend(items['nodes'])
            page = items['pageInfo']
            if page.get('hasNextPage') is False:
                return dict(header,lines=lines)
            cursor = page.get('endCursor')
            if page.get('hasNextPage') is not True or not isinstance(cursor,str) or not cursor or cursor in seen:
                raise IntegrationError('Shopify returned an invalid order cursor.', 502)
            seen.add(cursor)

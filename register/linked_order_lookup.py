"""Read a short list of native order candidates for one verified physical listing."""
from datetime import datetime, timezone
import re
from urllib.parse import urlencode, urlsplit

import integrations
from integrations import IntegrationError
from ledger import SKU_PATTERN
import shopify_api
from web_order_custody import valid_id


_LIMIT = 6
_ISO_DATETIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?')
_SHOPIFY_QUERY = """
query KeepLinkedOrderCandidates($filter: String!) {
  shop { myshopifyDomain currencyCode }
  orders(first: 6, query: $filter, sortKey: UPDATED_AT, reverse: true) {
    nodes { id createdAt updatedAt test displayFinancialStatus }
    pageInfo { hasNextPage }
  }
}
"""


def _time(value, *, gmt_field=False):
    try:
        if isinstance(value,str) and _ISO_DATETIME.fullmatch(value):
            value = datetime.fromisoformat(value.replace('Z','+00:00'))
        if not isinstance(value,datetime):
            raise ValueError
        if value.utcoffset() is None:
            if not gmt_field:
                raise ValueError
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    except (OverflowError,ValueError):
        raise IntegrationError('A valid order timestamp with a timezone is required.') from None


def _woo(config, product_id, since):
    if not valid_id(product_id):
        raise IntegrationError('Choose a WooCommerce listing with a verified numeric product ID.',409)
    if urlsplit(integrations._endpoint(config.get('url'))).query:
        raise IntegrationError('Use the configured WooCommerce storefront URL without a query string.',409)
    if any(not isinstance(config.get(key),str) or not config[key] for key in ('consumer_key','consumer_secret')):
        raise IntegrationError('The configured WooCommerce API credentials are missing.',409)
    fields = 'id,status,date_created_gmt,date_modified_gmt'
    query = urlencode({'product':product_id,'modified_after':integrations._iso(since),'dates_are_gmt':'true',
                       'per_page':_LIMIT,'orderby':'modified','order':'desc','_fields':fields})
    rows = integrations._wc_request(config,'orders?'+query)
    if not isinstance(rows,list) or len(rows)>_LIMIT:
        raise IntegrationError('WooCommerce returned an invalid candidate order page.',502)
    # The REST transport returns the body. A full page may have further matches.
    return rows,len(rows)==_LIMIT


def _shopify(config, sku, since):
    client = shopify_api.Client(config)
    query = f"sku:{sku} updated_at:>='{integrations._iso(since)}'"
    data = client.query(_SHOPIFY_QUERY,{'filter':query})
    client._check_shop(data)
    page = data.get('orders')
    if (not isinstance(page,dict) or not isinstance(page.get('nodes'),list) or len(page['nodes'])>_LIMIT
            or not isinstance(page.get('pageInfo'),dict) or type(page['pageInfo'].get('hasNextPage')) is not bool):
        raise IntegrationError('Shopify returned an invalid candidate order page.',502)
    return page['nodes'],page['pageInfo']['hasNextPage']


def find(config, sku, since_utc, *, product_id=None):
    """Return source identifiers and timestamps only; fetching an actual order is a separate operation."""
    if not isinstance(sku,str) or not re.fullmatch(SKU_PATTERN,sku):
        raise IntegrationError('Choose an exact physical-copy SKU.',409)
    since = _time(since_utc)
    provider = config.get('type') if isinstance(config,dict) else None
    if provider == 'woocommerce':
        rows,truncated = _woo(config,product_id,since)
    elif provider == 'shopify' and product_id is None:
        rows,truncated = _shopify(config,sku,since)
    else:
        raise IntegrationError('Choose the configured native channel and its matching listing identity.',409)

    seen, orders = set(), []
    for row in rows:
        if not isinstance(row,dict):
            raise IntegrationError('The marketplace returned an invalid order candidate.',502)
        if provider == 'woocommerce':
            order_id = row.get('id')
            status = row.get('status')
            valid_status = isinstance(status,str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,39}',status)
            created = _time(row.get('date_created_gmt'),gmt_field=True)
            updated = _time(row.get('date_modified_gmt'),gmt_field=True)
        else:
            order_id = shopify_api.gid_number(row.get('id'),'Order')
            if row['id'] != shopify_api.gid(order_id,'Order') or type(row.get('test')) is not bool:
                raise IntegrationError('Shopify returned an invalid order identity or test flag.',502)
            status = row.get('displayFinancialStatus')
            valid_status = isinstance(status,str) and re.fullmatch(r'[A-Z][A-Z_]{0,39}',status)
            created = _time(row.get('createdAt'))
            updated = _time(row.get('updatedAt'))
        if not valid_id(order_id) or order_id in seen or not valid_status or updated<created:
            raise IntegrationError('The marketplace returned duplicate or inconsistent order details.',502)
        seen.add(order_id)
        if updated < since or (provider=='shopify' and row['test']):
            continue
        orders.append({'order_id':order_id,'created_at':integrations._iso(created),
                       'updated_at':integrations._iso(updated),'status':status})
    return {'orders':orders,'truncated':truncated}

"""Read the current stock of an existing mapped storefront listing."""
import channel_stock
import integrations
import ledger
import shopify_api
import web_product_orders


def _same_sku(raw, mapping):
    return isinstance(raw,str) and raw.strip().upper()==mapping['remote_sku']


def _woo(config, mapping):
    product_id, variation_id=mapping['product_id'],mapping['variation_id']
    path=f'products/{product_id}'
    parent=integrations._wc_request(config,path)
    kind='variable' if variation_id else 'simple'
    if not isinstance(parent,dict) or type(parent.get('id')) is not int or parent['id']!=product_id or parent.get('type')!=kind:
        raise integrations.IntegrationError('The mapped WooCommerce product has a different identity or product type.',409)
    listing=parent
    if variation_id:
        listing=integrations._wc_request(config,f'{path}/variations/{variation_id}')
        if (not isinstance(listing,dict) or type(listing.get('id')) is not int or listing['id']!=variation_id
                or listing.get('parent_id',product_id)!=product_id):
            raise integrations.IntegrationError('WooCommerce returned a different variation for this product.',409)
    if not _same_sku(listing.get('sku'),mapping):
        raise integrations.IntegrationError('The WooCommerce listing SKU differs from its saved mapping.',409)
    if listing.get('manage_stock') is not True:
        raise integrations.IntegrationError('This listing needs its own tracked stock. Parent-managed or untracked quantities cannot be compared.',409)
    quantity=listing.get('stock_quantity')
    if type(quantity) is not int:
        raise integrations.IntegrationError('WooCommerce did not return an integer stock quantity.',502)
    issue=''
    if listing.get('backorders')!='no' or listing.get('backorders_allowed') is not False:
        issue='WooCommerce may accept backorders beyond its tracked stock. Check the listing controls.'
    elif parent.get('status')!='publish' or listing.get('status')!='publish' or listing.get('purchasable') is not True:
        issue='The product or variation is unpublished or unavailable for purchase.'
    elif quantity<0 or listing.get('stock_status')!=('instock' if quantity>0 else 'outofstock'):
        issue='WooCommerce stock status disagrees with its tracked quantity.'
    return quantity,'',issue


def _shopify(config, mapping):
    client=shopify_api.Client(config)
    variant_id=shopify_api.gid(mapping['variation_id'],'ProductVariant')
    data=client.query(shopify_api._BINDING_QUERY,{'variant':variant_id})
    client._check_shop(data)
    variant=data.get('productVariant')
    if not isinstance(variant,dict) or variant.get('id')!=variant_id or not _same_sku(variant.get('sku'),mapping):
        raise integrations.IntegrationError('The Shopify variant ID or SKU differs from its saved mapping.',409)
    item=variant.get('inventoryItem')
    if not isinstance(item,dict) or item.get('tracked') is not True:
        raise integrations.IntegrationError('Shopify inventory tracking is off for this variant.',409)
    shopify_api.gid_number(item.get('id'),'InventoryItem')
    levels=item.get('inventoryLevels')
    if (not isinstance(levels,dict) or not isinstance(levels.get('pageInfo'),dict)
            or levels['pageInfo'].get('hasNextPage') is not False or not isinstance(levels.get('nodes'),list)):
        raise integrations.IntegrationError('Shopify did not return all inventory locations. The shelf comparison is ambiguous.',409)
    active=[]
    for level in levels['nodes']:
        location=level.get('location') if isinstance(level,dict) else None
        if not isinstance(location,dict) or type(location.get('isActive')) is not bool:
            raise integrations.IntegrationError('Shopify returned an incomplete inventory location.',502)
        if location['isActive']:
            active.append(level)
    if len(active)!=1:
        raise integrations.IntegrationError('The mapped Shopify variant needs one active inventory location. Check its locations before comparing stock.',409)
    level=active[0]
    loc=level['location']
    loc_id=shopify_api.gid_number(loc.get('id'),'Location')
    name=loc.get('name') if isinstance(loc.get('name'),str) else ''
    amounts=level.get('quantities')
    stock=[r.get('quantity') for r in amounts if isinstance(r,dict) and r.get('name')=='available'] if isinstance(amounts,list) else []
    if len(stock)!=1 or type(stock[0]) is not int:
        raise integrations.IntegrationError('Shopify did not return a single available quantity for this location.',502)
    issue=''
    if variant.get('inventoryPolicy')!='DENY':
        issue='Shopify may sell beyond its available quantity. Check the variant’s overselling policy.'
    elif stock[0]<0:
        issue='Shopify reports a negative available quantity. Reconcile open orders.'
    return stock[0],f'{name[:120]} (#{loc_id})',issue


def inspect(db, payload):
    event=payload.get('event_id')
    if set(payload)!={'event_id'} or type(event) is not int or not 0<event<2**63:
        raise ledger.LedgerError('Choose a saved online listing.')
    def current():
        row=db.execute('SELECT * FROM web_product_bindings WHERE event_id=?',(event,)).fetchone()
        if not row:
            raise ledger.LedgerError('The listing mapping changed. Reopen Online listings.',409)
        return row
    row=current()
    config=web_product_orders._channels(db).get(row['channel'])
    if not config or config.get('type')!=row['provider']:
        raise ledger.LedgerError('The original storefront connection is unavailable.',409)
    channel_stock.check_scope(db,row['channel'],config)
    try:
        read=_woo if row['provider']=='woocommerce' else _shopify
        remote,location,issue=read(config,row)
    except integrations.IntegrationError as error:
        remote,location,issue=None,'',str(error)
    # The register can change while a storefront responds. Compare against the current mapping and shelf.
    with db:
        db.execute('BEGIN')
        row=current()
        eligible=web_product_orders.availability(db,row)['available']
    return dict(checked_at=ledger._now(),location=row['location'],eligible=eligible,remote=remote,
                remote_location=location,issue=issue,active=bool(row['active']))

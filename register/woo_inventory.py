"""Read and synchronize one WooCommerce simple product per physical inventory label."""
from decimal import Decimal
import re
from urllib.parse import quote

import integrations
from integrations import DepletedListing, IntegrationError
from ledger import SKU_PATTERN


class ExcessAvailability(IntegrationError):
    """The exact product still lists a unit which the register has withdrawn."""
    def __init__(self, product_id):
        super().__init__('WooCommerce still lists this unavailable physical copy.',409)
        self.product_id = product_id


def _validate_product(product, sku, expected_id):
    if (not isinstance(product,dict) or product.get('sku') != sku or product.get('type') != 'simple'
            or type(product.get('id')) is not int or not 0 < product['id'] <= 2**63-1):
        raise IntegrationError('WooCommerce SKU must identify exactly one simple product.',502)
    if expected_id is not None and product['id'] != expected_id:
        raise IntegrationError('This SKU now identifies a different WooCommerce product. Review its original listing.',409)
    stock = product.get('stock_quantity')
    if product.get('manage_stock') is not True or type(stock) is not int or stock not in (0,1):
        raise IntegrationError('Reconcile this WooCommerce listing. Its tracked stock must represent one physical copy.',409)


def _listing(config, payload, expected_id):
    sku, qty = payload.get('sku'), payload.get('quantity')
    if not isinstance(sku,str) or not re.fullmatch(SKU_PATTERN,sku) or type(qty) is not int or qty not in (0,1):
        raise IntegrationError('A physical SKU and a quantity of zero or one are required.',409)
    if expected_id is not None and (type(expected_id) is not int or not 0 < expected_id <= 2**63-1):
        raise IntegrationError('The saved WooCommerce product identifier is invalid.',409)
    if qty:
        if type(payload.get('price_cents')) is not int or payload['price_cents'] <= 0:
            raise IntegrationError('Set a positive asking price before publishing this item.',409)
        currency = integrations._wc_request(config,'data/currencies/current')
        if not isinstance(currency,dict) or currency.get('code') != 'EUR' or payload.get('currency','EUR') != 'EUR':
            raise IntegrationError('The connected WooCommerce store must price products in EUR.',409)
    products = integrations._wc_request(config,'products?sku='+quote(sku,safe=''))
    if not isinstance(products,list) or len(products) > 1:
        raise IntegrationError('WooCommerce returned an ambiguous SKU.',502)
    if not products:
        if expected_id is not None:
            raise IntegrationError('The previously linked WooCommerce product is missing or its SKU changed. Review the original listing.',409)
        return None
    _validate_product(products[0],sku,expected_id)
    return products[0]


def _verify_controls(product):
    if (product.get('backorders') != 'no' or product.get('sold_individually') is not True
            or product.get('backorders_allowed',False) is not False):
        raise IntegrationError('Verify that WooCommerce disables backorders and sells one unit per order.',409)
    expected_status = 'instock' if product['stock_quantity'] else 'outofstock'
    if 'stock_status' in product and product['stock_status'] != expected_status:
        raise IntegrationError('WooCommerce stock status disagrees with its tracked quantity.',409)


def _verify_price(product, price_cents):
    expected = Decimal(price_cents)/100
    if (product.get('sale_price') or integrations._number(product.get('regular_price')) != expected
            or ('price' in product and integrations._number(product['price']) != expected)):
        raise IntegrationError('The WooCommerce asking price differs from the register. Review its regular price and overrides.',409)


def inspect(config, payload, expected_product_id=None):
    """Read the current listing without changing its price, stock, settings, or publication."""
    product = _listing(config,payload,expected_product_id)
    qty = payload['quantity']
    if product is None:
        if qty:
            raise IntegrationError('The available physical copy has no matching WooCommerce listing.',409)
        return None
    _verify_controls(product)
    if product['stock_quantity'] != qty:
        if not qty:
            raise ExcessAvailability(product['id'])
        raise DepletedListing('Compare WooCommerce stock and open orders before restoring one unit.')
    if qty:
        _verify_price(product,payload['price_cents'])
    return product['id']


def deliver(config, payload, *, expected_product_id=None, confirm_scope=None):
    """Apply one register publication and return the provider ID that confirmed it."""
    product = _listing(config,payload,expected_product_id)
    if confirm_scope:
        confirm_scope()
    qty, sku = payload['quantity'], payload['sku']
    controls = {'backorders':'no','sold_individually':True}
    if product is None:
        if not qty:
            return None
        price = format(Decimal(payload['price_cents'])/100,'.2f')
        confirmed = integrations._wc_request(config,'products',method='POST',data={
            'type':'simple','status':'draft','name':payload['name'],'sku':sku,
            'regular_price':price,'manage_stock':True,'stock_quantity':1,**controls})
        _validate_product(confirmed,sku,None)
        if confirmed.get('status') != 'draft':
            raise IntegrationError('WooCommerce did not confirm that the new listing is a draft.',502)
    else:
        # A remote checkout can precede its webhook. Only a new draft starts at one.
        if qty:
            if not product['stock_quantity']:
                raise DepletedListing('Compare WooCommerce stock and open orders before restoring one unit.')
            if product.get('sale_price'):
                raise IntegrationError('Clear the WooCommerce sale-price override before syncing.',409)
            controls['regular_price'] = format(Decimal(payload['price_cents'])/100,'.2f')
        else:
            controls.update(manage_stock=True,stock_quantity=0)
        confirmed = integrations._wc_request(config,'products/'+str(product['id']),method='PUT',data=controls)
        _validate_product(confirmed,sku,product['id'])
    _verify_controls(confirmed)
    if confirmed['stock_quantity'] != qty:
        raise IntegrationError('WooCommerce did not acknowledge the requested inventory state.',502)
    if qty:
        _verify_price(confirmed,payload['price_cents'])
    return confirmed['id']

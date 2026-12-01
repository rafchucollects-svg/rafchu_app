"""Expose Rafchu Register's versioned HTTP operations as local stdio MCP tools."""
import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


CONTRACT = Path(__file__).resolve().parent / 'static' / 'openapi.json'
OPERATIONS = {
    'list_business_actions', 'post_business_action', 'get_capabilities', 'search_inventory', 'get_copy', 'list_changes',
    'receive_copy', 'list_pricing_targets', 'submit_listing_observation',
    'list_pending_buy_ins', 'get_buy_in_request', 'submit_buy_in_observation',
    'search_buy_in_printings', 'open_buy_in_quote', 'get_buy_in_quote', 'get_buy_in_quote_totals',
    'create_founder_ticket', 'list_founder_tickets', 'get_founder_ticket', 'update_founder_ticket',
}


class StoreError(Exception):
    """A register request could not be completed."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the register credential or a stock command through a redirect.
        return None


def configuration():
    origin = os.environ.get('RAFCHU_REGISTER_AGENT_URL', 'http://127.0.0.1:8775').rstrip('/')
    parts = urlsplit(origin)
    local = parts.hostname in ('localhost', '127.0.0.1', '::1')
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.path or parts.query or parts.fragment or
            not (parts.scheme == 'https' or (parts.scheme == 'http' and local))):
        raise StoreError('Set RAFCHU_REGISTER_AGENT_URL to the HTTPS store origin, or use local loopback HTTP.')
    token_path = os.environ.get('RAFCHU_REGISTER_AGENT_TOKEN_FILE')
    if token_path:
        try:
            token = Path(token_path).read_text(encoding='utf-8').strip()
        except OSError:
            raise StoreError('Unable to read RAFCHU_REGISTER_AGENT_TOKEN_FILE.') from None
    else:
        token = os.environ.get('RAFCHU_REGISTER_AGENT_TOKEN', '')
    if not token or not token.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise StoreError('Supply the token issued for this client using RAFCHU_REGISTER_AGENT_TOKEN_FILE or RAFCHU_REGISTER_AGENT_TOKEN.')
    return origin, token


def store_request(method, path, *, query=None, body=None, key=None):
    origin, token = configuration()
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    payload = None
    if body is not None:
        payload = json.dumps(body, allow_nan=False).encode()
        headers['Content-Type'] = 'application/json'
    if key is not None:
        if not isinstance(key,str) or not key or not key.isascii() or any(ord(c)<32 or ord(c)>126 for c in key):
            raise StoreError('Use a printable ASCII idempotency key.')
        headers['Idempotency-Key'] = key
    url = origin + path + ('?' + urlencode(query) if query else '')
    request = Request(url, data=payload, method=method, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                message = json.loads(exc.read(8192))['error']
            except (ValueError, KeyError, TypeError):
                message = 'The register declined the request.'
        raise StoreError(f'HTTP {exc.code}: {message}', exc.code) from None
    except (URLError, OSError, ValueError):
        raise StoreError('No readable reply from Rafchu Register. Retry a write with its original key and payload.') from None


def operations(spec):
    # Each tool ships the HTTP contract's exact field constraints, including nested offers.
    def resolve(item):
        if isinstance(item, list):
            return [resolve(x) for x in item]
        if isinstance(item, dict):
            result = {}
            if '$ref' in item:
                ref = spec
                for part in item['$ref'].removeprefix('#/').split('/'):
                    ref = ref[part]
                result = resolve(ref)
            result.update({k:resolve(v) for k,v in item.items() if k != '$ref'})
            return result
        return item

    result = {}
    for path, group in spec['paths'].items():
        for method, op in group.items():
            if method not in ('get','post','patch') or op.get('operationId') not in OPERATIONS:
                continue
            fields, required, bindings = {}, [], {}
            for parameter in resolve(group.get('parameters',[]) + op.get('parameters',[])):
                name = parameter['name']
                argument = 'idempotency_key' if name.lower() == 'idempotency-key' else name
                fields[argument] = dict(parameter['schema'])
                if parameter.get('description'):
                    fields[argument]['description'] = parameter['description']
                bindings[argument] = (parameter['in'], name)
                if parameter.get('required'):
                    required.append(argument)
            if 'requestBody' in op:
                request = resolve(op['requestBody'])
                fields['body'] = request['content']['application/json']['schema']
                required.append('body')
            schema = dict(type='object',properties=fields,required=required,additionalProperties=False)
            result[op['operationId']] = dict(path=path,method=method.upper(),schema=schema,
                read_only=op.get('x-keep-read-only',method=='get'),
                scope=op.get('x-keep-scope'),description=op.get('description') or op['summary'],bindings=bindings)
    return result


def invoke(op, arguments):
    if not isinstance(arguments,dict) or set(arguments)-op['schema']['properties'].keys():
        raise StoreError('Supply a JSON object using the arguments for this tool.')
    missing = set(op['schema']['required']) - arguments.keys()
    if missing:
        raise StoreError('Missing required arguments: ' + ', '.join(sorted(missing)))
    path = op['path']
    query = {}
    for arg,(place,name) in op['bindings'].items():
        if arg not in arguments:
            continue
        if place == 'path':
            value = arguments[arg]
            if op['schema']['properties'][arg].get('type') == 'integer':
                if type(value) is not int:
                    raise StoreError('Supply an integer for ' + name + '.')
                value = str(value)
            elif not isinstance(value,str):
                raise StoreError('Supply a string for ' + name + '.')
            path = path.replace('{' + name + '}',quote(value,safe=''))
        if place == 'query':
            value = arguments[arg]
            query[name] = str(value).lower() if isinstance(value,bool) else value
    return store_request(op['method'],path,query=query,body=arguments.get('body'),key=arguments.get('idempotency_key'))


async def serve():
    from jsonschema import ValidationError, validate
    from mcp import types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server

    ops = operations(json.loads(CONTRACT.read_text(encoding='utf-8')))

    async def list_tools(ctx, params):
        try:
            access = await asyncio.to_thread(invoke,ops['get_capabilities'],{})
            scopes = access['scopes']
        except StoreError:
            scopes = []
        return types.ListToolsResult(tools=[
            types.Tool(name=name,description=op['description'],inputSchema=op['schema'],
                       annotations=types.ToolAnnotations(readOnlyHint=op['read_only'], idempotentHint=True))
            for name, op in ops.items() if not op['scope'] or op['scope'] in scopes])

    async def call_tool(ctx, params):
        try:
            if params.name not in ops:
                raise StoreError('Unknown register tool.')
            op = ops[params.name]
            args = params.arguments or {}
            validate(args,op['schema'])
            value = await asyncio.to_thread(invoke,op,args)
            return types.CallToolResult(structuredContent=value,content=[types.TextContent(type='text',text=json.dumps(value,ensure_ascii=False))])
        except (StoreError, ValidationError) as exc:
            message = exc.message if isinstance(exc,ValidationError) else str(exc)
            return types.CallToolResult(isError=True,content=[types.TextContent(type='text',text=message)])

    server = Server('Rafchu Register',version='1',on_list_tools=list_tools,on_call_tool=call_tool)
    async with stdio_server() as (read,write):
        await server.run(read,write,server.create_initialization_options())


if __name__ == '__main__':
    try:
        if len(sys.argv)==1:
            asyncio.run(serve())
        elif len(sys.argv)==3 and sys.argv[1] in ('--call','--describe') and sys.argv[2] in OPERATIONS:
            op = operations(json.loads(CONTRACT.read_text(encoding='utf-8')))[sys.argv[2]]
            if sys.argv[1]=='--describe':
                print(json.dumps(op['schema'],ensure_ascii=False,indent=2))
            else:
                arguments = json.loads(sys.stdin.read() or '{}') if not sys.stdin.isatty() else {}
                print(json.dumps(invoke(op,arguments),ensure_ascii=False))
        else:
            usage = 'Usage: keep_mcp.py [--call TOOL | --describe TOOL] (JSON call arguments on stdin)\n' + ', '.join(sorted(OPERATIONS))
            if sys.argv[1:]==['--help']:
                print(usage)
            else:
                sys.exit(usage)
    except ModuleNotFoundError:
        sys.exit('Run this adapter using the Python environment with requirements-agents.txt installed.')
    except (ValueError,StoreError) as exc:
        sys.exit(str(exc))

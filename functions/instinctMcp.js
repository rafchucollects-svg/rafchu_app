"use strict";

// Stateless Streamable HTTP. Every tool call uses the same workspace-specific handler as OpenAPI.
const versions=["2025-11-25","2025-06-18","2025-03-26"];
const origins=new Set(["https://instinct.com","https://app.instinct.com","https://rafchu-tcg-app.web.app","https://rafchu-tcg-app.firebaseapp.com"]);
const bindings=()=>{
  const result=new Map();
  for(const [path,methods] of Object.entries(require("./instinctOpenapi").paths)){
    for(const [method,definition] of Object.entries(methods)){
      const properties={},required=[];
      for(const p of definition.parameters){
        const name=p.in==="header"?"idempotencyKey":p.name;
        properties[name]=p.schema;
        if(p.required)required.push(name);
      }
      if(definition.requestBody){
        if(method==="put"){
          properties.contentType={type:"string",enum:["image/jpeg","image/png","image/webp","application/pdf"]};
          properties.base64={type:"string",description:"File content encoded as base64."};
          required.push("contentType","base64");
        }else{
          properties.body=definition.requestBody.content["application/json"].schema;
          required.push("body");
        }
      }
      result.set(definition.operationId,{tool:{name:definition.operationId,description:definition.summary,inputSchema:{type:"object",properties,required,additionalProperties:false}},
        method:method.toUpperCase(),path});
    }
  }
  return result;
};
let tools;
async function handleMcp(req,res,{verify,business}){
  if(req.get("Origin") && !origins.has(req.get("Origin")))return res.status(403).json({error:"Unsupported client origin."});
  await verify();
  if(req.method!=="POST")return res.status(405).end();
  if(!req.is("application/json") || !req.get("Accept")?.includes("application/json") || !req.get("Accept")?.includes("text/event-stream"))return res.status(406).json({error:"Use Streamable HTTP JSON negotiation."});
  if(req.get("MCP-Protocol-Version") && !versions.includes(req.get("MCP-Protocol-Version")))return res.status(400).json({error:"Unsupported MCP protocol version."});
  const message=req.body;
  const envelope=(value)=>({jsonrpc:"2.0",id:message?.id??null,...value});
  const fail=(code,msg)=>res.json(envelope({error:{code,message:msg}}));
  if(!message || message.jsonrpc!=="2.0"||Array.isArray(message)||typeof message.method!=="string")return fail(-32600,"Invalid JSON-RPC request.");
  if(message.id===undefined)return res.status(202).end();
  if(message.method==="initialize"){
    const requested=message.params?.protocolVersion;
    return res.json(envelope({result:{protocolVersion:versions.includes(requested)?requested:versions[0],capabilities:{tools:{}},serverInfo:{name:"rafchu-instinct",version:"1.0"}}}));
  }
  if(message.method==="ping")return res.json(envelope({result:{}}));
  tools ||= bindings();
  if(message.method==="tools/list")return res.json(envelope({result:{tools:[...tools.values()].map(v=>v.tool)}}));
  if(message.method!=="tools/call")return fail(-32601,"Unknown method.");
  const binding=tools.get(message.params?.name), args=message.params?.arguments;
  if(!binding||!args||typeof args!=="object" || Array.isArray(args))return fail(-32602,"Choose a supported tool and supply arguments.");
  const schema=binding.tool.inputSchema;
  if(schema.required.some(k=>!Object.hasOwn(args,k)) || Object.keys(args).some(k=>!Object.hasOwn(schema.properties,k)) ||
    !["rafchu","iida"].includes(args.workspace))return fail(-32602,"Supply the required arguments and choose an explicit workspace.");
  const headers={authorization:req.get("Authorization"),"content-type":args.contentType||"application/json","idempotency-key":args.idempotencyKey};
  const query={...args};for(const k of ["workspace","idempotencyKey","body","base64","contentType"])delete query[k];
  let rawBody;
  if(binding.method==="PUT"){
    if(typeof args.base64!=="string" || args.base64.length>28*1024*1024 || !/^[A-Za-z0-9+/]*={0,2}$/.test(args.base64))return fail(-32602,"Supply base64 file content.");
    rawBody=Buffer.from(args.base64,"base64");
  }
  const input={method:binding.method,path:binding.path.replace("{workspace}",args.workspace),query,body:args.body,rawBody,
    get:name=>headers[name.toLowerCase()],is:type=>type===headers["content-type"]};
  const output={statusCode:200,set(){return this;},status(value){this.statusCode=value;return this;},type(value){this.mime=value;return this;},json(value){this.value=value;return this;},
    send(value){this.value={mimeType:this.mime||"application/octet-stream",base64:(Buffer.isBuffer(value)?value:Buffer.from(value)).toString("base64")};return this;},end(){return this;}};
  await business(input,output);
  const value=output.value??{ok:true};
  // Keep the entire binary result in one MCP field. Duplicating base64 into the text fallback
  // would exceed the HTTPS response limit for supported 20 MiB PDFs.
  const text=binding.method==="GET" && typeof value.base64==="string" && value.mimeType
    ? "File content is in structuredContent.base64 ("+value.mimeType+")." : JSON.stringify(value);
  return res.json(envelope({result:{isError:output.statusCode>=400,content:[{type:"text",text}],structuredContent:value}}));
}
module.exports={handleMcp};

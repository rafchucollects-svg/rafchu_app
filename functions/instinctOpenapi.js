"use strict";
const {BASE,RESOURCES,FILES}=require("./instinctBusiness");
const object={type:"object",additionalProperties:true};
const scope={name:"workspace",in:"path",required:true,schema:{type:"string",enum:["rafchu","iida"]}};
const query=(name,required=false,enumValues)=>({name,in:"query",required,schema:{type:"string",...(enumValues?{enum:enumValues}:{})}});
const key={name:"Idempotency-Key",in:"header",required:true,schema:{type:"string",minLength:8,maxLength:121}};
const resource=query("resource",true,Object.keys(RESOURCES));
const file=[query("category",true,Object.keys(FILES)),query("file",true)];
const generation={...query("generation",true),description:"Existing file generation returned by GET with metadata=true. Use new for a fresh upload."};
const success={description:"Operation result",content:{"application/json":{schema:object}}};
const endpoint=(operationId,summary,parameters,extra={})=>({operationId,summary,parameters:[scope,...parameters],responses:{200:success},...extra});
const operation={type:"object",required:["op","resource"],properties:{
  op:{type:"string",enum:["create","patch","delete"]},resource:{type:"string",enum:Object.keys(RESOURCES)},
  id:{type:"string",description:"Record ID for collection-backed resources. Omit for inventory, pendingDeals and other singleton documents."},
  fields:{type:"object",description:"Firestore typed fields. For example {amount:{integerValue:'1200'}}. Patch changes only supplied fields. Preserve other items when replacing an inventory array.",additionalProperties:object},
  version:{type:"string",description:"Use the exact updateTime returned by read for patch or delete."},
  serverTimestamps:{type:"array",items:{type:"string"},description:"Fields to set to the Firestore commit timestamp, including historical receipt creation fields."}
}};
module.exports={openapi:"3.1.0",info:{title:"Rafchu business records for Instinct",version:"1.0.0",
  description:"Use your dedicated Instinct bearer credential. Select a workspace explicitly for every operation. Start with capabilities. Inventory is one document whose items array represents the current stock; for sales or reconciliation use an atomic commit for all affected records. Existing owner validation and immutable-history rules apply."},
  servers:[{url:BASE}],security:[{instinctBearer:[]}],components:{securitySchemes:{instinctBearer:{type:"http",scheme:"bearer"}}},paths:{
    "/v1/{workspace}/capabilities":{get:endpoint("getCapabilities","Verify the agent, owner and selected workspace and list resources",[])},
    "/v1/{workspace}/read":{get:endpoint("readBusinessRecord","Read one business record and its precise updateTime",[resource,query("id")])},
    "/v1/{workspace}/list":{get:endpoint("listBusinessRecords","List records within a named business resource",[resource,query("pageToken")])},
    "/v1/{workspace}/deal":{post:endpoint("postCounterDeal","Post a sale, buy-in or stock trade using Rafchu counter pricing, tax and consignment calculations",[key],{requestBody:{required:true,content:{"application/json":{schema:{type:"object",required:["kind","currency","version"],properties:{
      kind:{type:"string",enum:["sale","buy","trade"]},currency:{type:"string",description:"Register primary currency; supply agreed prices in this currency."},version:{type:"string",description:"Inventory updateTime from read, or new for the first buy-in to an empty workspace."},agreedTotal:{type:"string"},details:object,
      lines:{type:"array",items:{type:"object",required:["entryId","unitPrice","quantity"],properties:{entryId:{type:"string"},unitPrice:{type:"string"},quantity:{type:"integer",minimum:1}}}},
      incoming:{type:"array",items:{type:"object",required:["item","market","offer"],properties:{item:object,market:{type:"number"},offer:{type:"number"}}}},outgoing:{type:"array",items:object},cashAmount:{type:"string"},cashDirection:{type:"string",enum:["in","out"]}
    }}}}}})},
    "/v1/{workspace}/publish":{post:endpoint("publishBusinessRecord","Explicitly enable or disable inventory sharing, or issue a trade offer link",[key],{requestBody:{required:true,content:{"application/json":{schema:{type:"object",required:["confirmPublication","record"],properties:{confirmPublication:{type:"boolean"},record:operation}}}}}})},
    "/v1/{workspace}/commit":{post:endpoint("commitBusinessChanges","Create, patch or delete workspace records atomically",[key],{requestBody:{required:true,content:{"application/json":{schema:{type:"object",required:["operations"],properties:{operations:{type:"array",minItems:1,maxItems:20,items:operation}}}}}}})},
    "/v1/{workspace}/operation":{get:endpoint("getBusinessOperation","Check the immutable receipt for a submitted commit",[query("key",true)])},
    "/v1/{workspace}/file":{
      get:endpoint("readBusinessFile","Read the selected workspace file",[...file,query("metadata",false,["true"])],{responses:{200:{description:"Original file bytes or generation metadata",content:{"application/octet-stream":{schema:{type:"string",format:"binary"}}}}}}),
      put:endpoint("writeBusinessFile","Upload or replace an image or PDF",[...file,generation,key],{requestBody:{required:true,content:Object.fromEntries(["image/jpeg","image/png","image/webp","application/pdf"].map(m=>[m,{schema:{type:"string",format:"binary"}}]))}}),
      delete:endpoint("deleteBusinessFile","Delete the specified workspace file",[...file,generation,key],{responses:{200:success}})
    }
  }};

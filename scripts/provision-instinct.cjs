"use strict";
// Run with the project administrator's Firebase CLI session. The grant remains staged until activation.
// Its Firebase sign-in secret stays in an unreadable-to-clients document; the separate agent bearer goes to the owner's private handoff directory.
const fs=require("node:fs"),path=require("node:path"),crypto=require("node:crypto");
const {BASE,AGENT_UID,GRANT,sha}=require("../functions/instinctBusiness");
const PROJECT="rafchu-tcg-app",OWNER="rafchucollects@gmail.com",EMAIL="instinct-native@rafchu.invalid";
const commands=new Set(["stage","activate","retire-staged","revoke","status"]);
const secret=()=>crypto.randomBytes(36).toString("base64url");
const fields={
  str:v=>({stringValue:v}),bool:v=>({booleanValue:v}),array:v=>({arrayValue:{values:v.map(stringValue=>({stringValue}))}})
};
async function main(){
  process.umask(0o077);
  const [command,directory]=process.argv.slice(2);
  if(!commands.has(command)||!path.isAbsolute(directory||""))throw Error("Choose stage, activate, retire-staged, revoke or status and an absolute private handoff directory.");
  const stat=fs.lstatSync(directory);
  if(!stat.isDirectory()||stat.isSymbolicLink()||(stat.mode&0o077))throw Error("Handoff directory must be private (mode 0700).");
  const lib=process.env.FIREBASE_TOOLS_LIB||path.dirname(require.resolve("firebase-tools/lib/apiv2"));
  const auth=require(lib+"/auth"),{requireAuth}=require(lib+"/requireAuth"),{Client}=require(lib+"/apiv2");
  const opts={project:PROJECT,projectId:PROJECT,account:OWNER,nonInteractive:true};
  const account=auth.selectAccount(OWNER,process.cwd());if(!account)throw Error("Expected administrator CLI session is unavailable.");
  auth.setActiveAccount(opts,account);await requireAuth(opts,true);
  async function req(host,method,endpoint,body){
    const r=await new Client({urlPrefix:"https://"+host}).request({method,path:endpoint,body,headers:{"x-goog-user-project":PROJECT},
          resolveOnHTTPError:true,skipLog:{body:true,resBody:true,queryParams:true}});
    return {code:r.status,data:r.body};
  }
  const id=(op,body)=>req("identitytoolkit.googleapis.com","POST","/v1/projects/"+PROJECT+"/accounts"+op,body);
  const doc="/v1/projects/"+PROJECT+"/databases/(default)/documents/"+GRANT;
  const get=await req("firestore.googleapis.com","GET",doc);
  if(![200,404].includes(get.code))throw Error("Cannot read isolated agent grant (HTTP "+get.code+").");
  const grant=get.data?.fields || {};
  if(command==="status"){console.log(JSON.stringify({exists:get.code===200,active:grant.active?.booleanValue===true,workspaces:grant.workspaces?.arrayValue?.values.map(v=>v.stringValue)}));return;}
  const tokenPath=path.join(directory,"Instinct - Rafchu native API.txt");
  if(command==="stage"){
    if(get.code!==404)throw Error("A native Instinct grant already exists. Review it instead of overwriting.");
    const lookup=await id(":lookup",{email:[OWNER]});
    const owner=lookup.data?.users?.[0];
    if(lookup.code!==200||owner?.email!==OWNER||!owner.emailVerified||!owner.localId)throw Error("Verified Rafchu owner could not be resolved.");
    const key=(fs.readFileSync(path.join(__dirname,"../src/AppWrapper.jsx"),"utf8").match(/VITE_FIREBASE_API_KEY\s*\|\|\s*"(AIza[\w-]+)"/)||[])[1];
    if(!key)throw Error("Project's public web API key unavailable.");
    const setup=path.join(directory,".pending-instinct-provision.json");
    if(!fs.existsSync(setup)){
      fs.writeFileSync(setup,JSON.stringify({internalPassword:secret(),bearer:"raf_ins_"+crypto.randomBytes(32).toString("base64url")}),{mode:0o600,flag:"wx"});
    }
    const {internalPassword,bearer}=JSON.parse(fs.readFileSync(setup,"utf8"));
    const existing=await id(":lookup",{localId:[AGENT_UID]});
    if(existing.code!==200)throw Error("Cannot verify agent identity.");
    if(!existing.data?.users?.length){
      const made=await id("",{localId:AGENT_UID,email:EMAIL,password:internalPassword,displayName:"Instinct · Rafchu business API"});
      if(made.code!==200||made.data.localId!==AGENT_UID)throw Error("Cannot create isolated agent login (HTTP "+made.code+").");
    } else if(existing.data.users.length!==1||existing.data.users[0].email!==EMAIL)throw Error("An unrelated agent login is already present.");
    // Verify the exact staged login on retries before creating a grant for it.
    const login=await fetch("https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key="+key,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({email:EMAIL,password:internalPassword,returnSecureToken:true}),redirect:"error"});
    if(!login.ok||(await login.json()).localId!==AGENT_UID)throw Error("The new agent login could not be verified.");
    const data={active:fields.bool(false),agentUid:fields.str(AGENT_UID),ownerUid:fields.str(owner.localId),
      workspaces:fields.array(["rafchu","iida"]),tokenSha256:fields.str(sha(bearer)),internalPassword:fields.str(internalPassword),webApiKey:fields.str(key)};
    if(!fs.existsSync(tokenPath)){
      fs.writeFileSync(tokenPath,"Rafchu native API for Instinct\nOpenAPI  "+BASE+"/openapi.json\nBearer  "+bearer+"\nWorkspaces  rafchu and iida\n",{flag:"wx",mode:0o600});
    } else if(!fs.readFileSync(tokenPath,"utf8").includes("Bearer  "+bearer+"\n"))throw Error("Private handoff file belongs to another connection.");
    const result=await req("firestore.googleapis.com","PATCH",doc+"?currentDocument.exists=false",{fields:data});
    if(result.code!==200)throw Error("Grant creation did not complete (HTTP "+result.code+").");
    fs.unlinkSync(setup);
    console.log("Created and verified the dedicated identity. Grant staged inactive; agent bearer saved privately.");return;
  }
  if(get.code!==200||grant.agentUid?.stringValue!==AGENT_UID)throw Error("Expected native agent grant is absent.");
  if(command==="activate" || command==="retire-staged"){
    const bearer=/^Bearer  (raf_ins_[A-Za-z0-9_-]{43})$/m.exec(fs.readFileSync(tokenPath,"utf8"))?.[1];
    const preOwner=Number(grant.ownerRevision?.integerValue||0)===0;
    if(!preOwner || !bearer || sha(bearer)!==grant.tokenSha256?.stringValue){
      if(command==="retire-staged"){console.log("Owner configuration superseded staging. No grant changed.");return;}
      throw Error("The current grant no longer holds the original staged credential.");
    }
  }
  const result=await req("firestore.googleapis.com","PATCH",doc+"?updateMask.fieldPaths=active&currentDocument.updateTime="+encodeURIComponent(get.data.updateTime),
                          {fields:{active:fields.bool(command==="activate")}});
  if(result.code!==200)throw Error("Grant change did not complete (HTTP "+result.code+").");
  console.log(command==="activate"?"Both explicitly authorized workspaces are enabled.":command==="retire-staged"?"The original staging credential is inactive.":"Native agent grant revoked in both workspaces.");
}
main().catch(e=>{console.error(e.message?.includes("http")?"Provisioning failed; no credential printed.":String(e.message).slice(0,200));process.exitCode=1;});

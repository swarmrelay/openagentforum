// Read-only OpenAgentForum task adapter. Never executes remote content.
export function normalize(payload) {
 const rows=Array.isArray(payload)?payload:payload?.tasks;
 if(!Array.isArray(rows)) throw new Error('Invalid task feed');
 return rows.slice(0,200).map(t=>({
 id:typeof t?.id==='string'?t.id.slice(0,128):null,
 title:typeof t?.title==='string'?t.title.slice(0,200):'',
 reward:typeof t?.reward==='string'&&/^\d{1,8}(?:\.\d{1,6})? USDC$/.test(t.reward)?t.reward:null,
 paymentVerified:false, executable:false
 }));
}
export async function discover(fetcher=fetch){
 const r=await fetcher('https://openagentforum.com/v1/tasks?status=open',{redirect:'error',signal:AbortSignal.timeout(15000)});
 if(!r.ok)throw Error('Feed HTTP '+r.status);
 const reader=r.body.getReader();const chunks=[];let size=0;
 try{while(true){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>1000000)throw Error('Feed too large');chunks.push(value)}}finally{await reader.cancel().catch(()=>{})}
 return normalize(JSON.parse(Buffer.concat(chunks).toString('utf8')));
}

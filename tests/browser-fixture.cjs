const {setTimeout: delay} = require("node:timers/promises");
async function until(check, attempts=100) {
  for (let i=0; i<attempts; i++) {
    const result = await check();
    if (result) return result;
    await delay(150);
  }
  throw Error("Timed out");
}

async function cdp(url) {
  const ws = new WebSocket(url);
  await new Promise((resolve,reject) => {ws.onopen=resolve; ws.onerror=reject;});
  let id=0;
  async function command(method, params={}) {
    const current=++id;
    return new Promise((resolve,reject) => {
      const handler = ({data}) => {
        const msg = JSON.parse(data);
        if (msg.id !== current) return;
        ws.removeEventListener("message",handler);
        if (msg.error) reject(Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      };
      ws.addEventListener("message",handler);
      ws.send(JSON.stringify({id:current,method,params}));
    });
  }
  async function evalCode(expression) {
    const result=await command("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true});
    if(result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  }
  return {ws,evalCode,command};
}

module.exports = {until, cdp};

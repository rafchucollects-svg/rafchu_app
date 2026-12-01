'use strict';

(() => {
  const endpoint = '/api/buy-in-agents';
  const ticketTasks = [
    {key:'tickets', label:'Create shop tickets', detail:'File agreed actions for Rafchu, Shop team or both.', scopes:['tickets:create'],
      button:'ticket-permission', command:'set_ticket_creation', enable:'Allow creating shop tickets', remove:'Remove permission to create tickets'},
    {key:'ticket-read', label:'Read shop tickets', detail:'Search the whole board and read ticket details and revisions.', scopes:['tickets:read'],
      button:'ticket-read-permission', command:'set_ticket_read', enable:'Allow reading shop tickets', remove:'Remove permission to read tickets'},
    {key:'ticket-update', label:'Edit shop tickets', detail:'Change the title, description, assignees or status of an existing ticket.', scopes:['tickets:update'],
      button:'ticket-update-permission', command:'set_ticket_update', enable:'Allow editing shop tickets', remove:'Remove permission to edit tickets'},
  ];
  const tasks = [
    {key:'business', label:'Instinct · Write business records', detail:'Allow the named Instinct connection to post the register’s business actions, including sales, buy-ins, prices, stock changes, till and financial records.', scopes:['business:write']},
    {key:'inventory', label:'Look up inventory', detail:'Search cards and read individual copy details.', scopes:['inventory:read']},
    {key:'history', label:'Read stock movements', detail:'Read recorded changes to physical inventory.', scopes:['events:read']},
    {key:'quotes', label:'Research purchase quotes', detail:'Receive Price checker requests and check Cardmarket listings for raw cards or Card Ladder sales for graded cards.', scopes:['buyins:read','buyins:submit']},
    {key:'open-quotes', label:'Open purchase quotes', detail:'Start a Price checker quote from a card photo or description and read the shop’s cash and store-credit offers. Select Research purchase quotes to submit market evidence too.', scopes:['buyins:create']},
    {key:'prices', label:'Update asking prices', detail:'Submit listing evidence. The store’s pricing policy can apply a new asking price.', scopes:['pricing:read','pricing:submit']},
    {key:'receive', label:'Receive stock', detail:'Create physical copies in the register and record their intake.', scopes:['inventory:receive']},
    ...ticketTasks,
  ];
  let setup;

  function current(page) {
    return setup === page && page.root.isConnected && !state.demo &&
      state.user?.role === 'owner' && state.user.id === page.owner;
  }

  function scopesFor(agent) {
    return agent.scopes || (agent.id.startsWith('buyer:') ? ['buyins:read','buyins:submit'] : []);
  }

  function accessText(agent) {
    const scopes = scopesFor(agent);
    return tasks.filter(task => task.scopes.every(scope => scopes.includes(scope))).map(task => task.label).join(' · ');
  }

  function displayName(id) {
    const slug = id.split(':').pop();
    const names = {instinct:'Instinct', dots:'Dots', grokbot:'Grokbot'};
    return Object.hasOwn(names, slug) ? names[slug] : slug.replace(/(^|-)([a-z])/g, (_, dash, ch) => (dash ? ' ' : '') + ch.toUpperCase());
  }

  function status(agent) {
    return !agent.active ? 'Revoked' : agent.verified_at ? 'Connection verified' : 'Waiting for assistant';
  }

  function badge(agent) {
    return '<span class="setup-badge '+(!agent.active ? 'revoked' : agent.verified_at ? 'verified' : '')+'">'+status(agent)+'</span>';
  }

  function action(key, label, style='secondary') {
    return '<button type="button" class="btn '+style+'" data-setup-action="'+key+'">'+label+'</button>';
  }

  function setMessage(page, text, error=false) {
    const slot = page.root.querySelector(error ? '[data-setup-error]' : '[data-setup-status]');
    if (slot) slot.textContent = text;
  }

  function clearSecret(page) {
    const field = page.root.querySelector('[data-setup-secret]');
    if (field) field.value = '';
    for (const control of page.root.querySelectorAll('[data-webhook-secret]')) control.value = '';
  }

  function deliveryPanel(client) {
    if (!client) return '';
    const name=esc(displayName(client.id));
    return '<section class="panel setup-panel"><h3>Price checker requests for '+name+'</h3><p>'+
      'Give '+name+' these instructions once. Its host controls how often it checks the register for requests.</p>'+
      '<button type="button" class="btn secondary" data-setup-action="copy-polling" data-id="'+esc(client.id)+'">Copy polling instructions</button>'+
      '<details'+(client.configured?' open':'')+'><summary>Webhook delivery</summary><p>'+
      (client.configured ? 'Research requests are sent to <strong>'+esc(client.host)+'</strong>.' :
        'Add a webhook to notify '+name+' as soon as staff click Ask AI Assitant.')+
      ' The receiver opens the request with this connection’s store credential. A hosted workflow needs a reachable HTTPS address for this register.</p>'+
      '<form data-setup-delivery="'+esc(client.id)+'" data-revision="'+esc(client.revision)+'">'+
      '<label class="field"><span>'+ (client.configured?'New receiver URL':name+' receiver URL')+
      '</span><input type="url" name="url" required maxlength="4096" placeholder="https://…" autocomplete="off" spellcheck="false" data-webhook-secret></label>'+
      '<label class="field"><span>Receiver bearer token (optional)</span><input type="password" name="token" maxlength="2048" autocomplete="off" data-webhook-secret>'+
      '<small>Use the token issued by the receiving workflow, if it requires one.</small></label>'+
      '<div class="setup-actions"><button type="submit" class="btn primary">'+(client.configured?'Replace receiver':'Save receiver')+'</button>'+
      (client.configured?'<button type="button" class="btn secondary" data-setup-action="clear-receiver" data-id="'+esc(client.id)+'">Disconnect receiver</button>':'')+
      '</div></form></details></section>';
  }

  function shell(page, html) {
    clearSecret(page);
    page.root.innerHTML = html+'<p class="setup-feedback" data-setup-error role="alert"></p>'+
      '<div data-setup-retry hidden>'+action('retry','Refresh connections')+'</div>'+
      '<p class="setup-feedback" data-setup-status role="status"></p>';
  }

  function showList(page) {
    page.selected = null;
    const rows = page.agents.map(agent => '<li class="setup-row"><div><strong>'+esc(displayName(agent.id))+'</strong> '+
      badge(agent)+'<p>'+esc(accessText(agent))+'</p><small>'+esc(agent.id)+'</small></div>'+
      '<button type="button" class="btn secondary" data-setup-action="manage" data-id="'+esc(agent.id)+'">'+
      (agent.active && !agent.verified_at ? 'Resume setup' : 'Manage connection')+'</button></li>').join('');
    const connections = rows ? '<section class="panel setup-panel"><h2>Your connections</h2><ul class="setup-list">'+rows+'</ul></section>' : '';
    const managed=new Set(page.agents.map(agent=>agent.id));
    const fileReceivers=page.delivery.filter(client=>!managed.has(client.id)).map(deliveryPanel).join('');
    shell(page, connections+fileReceivers+'<section class="panel setup-panel"><h2>Connect an assistant</h2>'+
      '<p>Choose what your assistant can do, save a store token in its connection settings, then ask it to verify access. The assistant needs HTTP, OpenAPI or local MCP support.</p>'+
      '<form data-setup-create><label class="field"><span>Connection name</span><input name="name" maxlength="32" '+
      'autocomplete="off" spellcheck="false" required placeholder="e.g. Instinct, Dots or Grokbot"></label>'+
      '<fieldset class="setup-tasks"><legend>What can this assistant do?</legend>'+
      tasks.filter(task => !ticketTasks.includes(task) || state.can_manage_founder_tickets).map(task => '<label><input type="checkbox" name="task" value="'+task.key+'"'+(task.key === 'inventory' ? ' checked' : '')+
        '><span><strong>'+task.label+'</strong><small>'+task.detail+'</small></span></label>').join('')+
      '</fieldset><button type="submit" class="btn primary">Create connection</button></form></section>'+
      '<p class="setup-note">Built-in AI image review is configured separately. <a href="/agent-guide" target="_blank" rel="noopener">Integration guide ↗</a></p>');
  }

  function pollingInstructions(id) {
    return 'Use the saved Rafchu Register credential for '+id+' at '+location.origin+'. Set up recurring API pickup in your host. For Instinct, check every 5 minutes. Other hosts may check every 10 seconds if supported. Stay quiet when the queue is empty and confirm the interval you enabled.\n'+
      'On each check, call GET /api/v1/buy-ins/pending?requested_only=true or list_pending_buy_ins(requested_only=true). Follow next_after_id using after_id for more results. Start each scheduled check from the first page.\n'+
      'For each pending request, open its api_url with the same credential. Check current Cardmarket listings for the exact raw printing, finish, language and condition. For graded cards, check authorized Card Ladder completed sales for the exact printing, grader and grade.\n'+
      'Return each quote’s evidence to Rafchu Register using POST /api/v1/buy-ins/observations or submit_buy_in_observation, following the store’s OpenAPI schema. Set the Idempotency-Key (MCP idempotency_key) to request_id:quote_id using the actual IDs. Reuse that key and the identical observation body when retrying.';
  }

  function ticketInstructions(scopes) {
    const instructions = ['Use Rafchu Register to track commitments Rafchu and Shop team agree to in this chat.'];
    if (scopes.includes('tickets:read')) instructions.push('Before filing an action, search with list_founder_tickets (GET /api/v1/founder-tickets). Use distinctive words and the assignee, include completed work, and follow next_before as before until the search is complete. Read a possible match with get_founder_ticket. If several tickets could match, ask which one the founders mean.');
    if (scopes.includes('tickets:update')) instructions.push('When an existing commitment changes, call update_founder_ticket (PATCH /api/v1/founder-tickets/{id}) with its latest revision and only the changed fields. On HTTP 409, check the latest ticket and reconcile the change before retrying.');
    if (scopes.includes('tickets:create')) instructions.push('For a new commitment, call create_founder_ticket once. Supply a short action title and the agreed assignees (rafchu, team, or both in one ticket). Ask if ownership is unclear. Use a stable Idempotency-Key per original chat message and action. Reuse the key and body on a delivery retry.');
    instructions.push('Refer to the same ticket when the discussion continues. After a successful write, share its number and returned url in chat.');
    return instructions.join(' ');
  }

  function handoff(agent) {
    const origin = location.origin;
    const scopes = scopesFor(agent);
    const canResearch = tasks[2].scopes.every(scope=>scopes.includes(scope));
    return 'Connect to Rafchu Register at '+origin+'. Import '+origin+'/api/v1/openapi.json or use its HTTPS endpoints. '+
      'Use the bearer token saved in your secret settings. Make a read-only GET request to '+origin+
      '/api/v1/capabilities and report the client_id and scopes returned. Expected client_id is '+agent.id+
      '. Expected scopes are '+scopes.join(', ')+'.'+
      (ticketTasks.some(task => scopes.includes(task.scopes[0])) ? '\n'+ticketInstructions(scopes) : '')+
      (scopes.includes('buyins:create') ? '\nWhen I ask you to price cards from a photo or description, use search_buy_in_printings (GET /api/v1/buy-ins/printings) to match the name, set and collector number. Confirm any unclear printing, finish, language or condition with me. Use the matching catalog_id and canonical number when you call open_buy_in_quote once per identified printing. Use a distinct idempotency key for each card and reuse the same key and body on a retry. '+
        (canResearch ? 'Check fresh comparable listings or graded sales and submit each observation against its quote ID. ' : '')+
        'Read each updated result with get_buy_in_quote. For multiple cards or copies, confirm quantities and call get_buy_in_quote_totals with the quote IDs and quantities. Report the register’s per-card cash and store-credit offers and its totals in euros. Refresh expired quotes and check missing evidence before giving a total. If any cards still need pricing, identify them and label any partial amount as a subtotal.' : '')+
      (canResearch ? '\n'+pollingInstructions(agent.id)+
        '\nOn a price_checker.research_requested webhook notification, open request_url with the same credential and process the pending quote IDs.' : '');
  }

  function mcpConfig(agent) {
    return JSON.stringify({mcpServers:{'rafchu-register':{
      command:'/absolute/path/to/Rafchu Register/data/agent-venv/bin/python',
      args:['-B','/absolute/path/to/Rafchu Register/keep_mcp.py'],
      env:{RAFCHU_REGISTER_AGENT_URL:location.origin, RAFCHU_REGISTER_AGENT_TOKEN_FILE:'/private/client-secrets/'+agent.id.split(':').pop()+'.token'},
    }}}, null, 2);
  }

  function detail(page, agent, token='') {
    page.selected = agent;
    const existingToken = token || page.root.querySelector('[data-setup-secret]')?.value;
    const localOnly = ['localhost','127.0.0.1','[::1]'].includes(location.hostname);
    const scopes = scopesFor(agent);
    const mayOpen = scopes.includes('buyins:create');
    const hasTicketAccess = ticketTasks.some(task => scopes.includes(task.scopes[0]));
    if (hasTicketAccess && !state.can_manage_founder_tickets) {
      shell(page, action('back','← All connections')+'<h2>'+esc(displayName(agent.id))+'</h2><p>A founder manages this connection.</p>');
      return;
    }
    const ticketPermission = agent.active && agent.id.startsWith('assistant:') && state.can_manage_founder_tickets ?
      '<section class="panel setup-panel"><h3>Shop tickets</h3><ul class="setup-list">'+ticketTasks.map(task => {
        const enabled = scopes.includes(task.scopes[0]);
        const control = enabled && scopes.length === 1 ? '<small>Revoke access below to remove the last permission.</small>' :
          action(task.button, enabled ? task.remove : task.enable);
        return '<li class="setup-row"><div><strong>'+task.label+'</strong><p>'+task.detail+'</p></div>'+control+'</li>';
      }).join('')+'</ul>'+(hasTicketAccess ? action('copy-ticket-instructions','Copy group chat instructions') : '')+'</section>' : '';
    const canWrite = scopes.includes('business:write');
    const businessPermission = agent.active && agent.id === 'assistant:instinct' ?
      '<section class="panel setup-panel"><h3>Business write access</h3>' +
      (canWrite && scopes.length===1 ? '<p>Revoke access below to remove this connection.</p>' :
        action('business-permission',canWrite ? 'Remove business write access' : 'Allow business writes'))+'</section>' : '';
    const quotePermission = agent.active && agent.id.startsWith('assistant:') ?
      '<section class="panel setup-panel"><h3>Open purchase quotes</h3><p>'+
      (mayOpen ? esc(displayName(agent.id))+' can open' : 'Allow '+esc(displayName(agent.id))+' to open')+
      ' Price checker quotes from photos or card details using its saved token.</p>'+
      (mayOpen && scopes.length === 1 ? '<p>To remove its only permission, revoke access below.</p>' :
        action('quote-permission',mayOpen ? 'Remove permission to open quotes' : 'Allow opening purchase quotes'))+'</section>' : '';
    const config = agent.active ? '<section class="panel setup-panel"><h3>Configure your assistant</h3>'+
      (existingToken ? '<div class="setup-private"><label class="field"><span>One-time bearer token</span>'+
      '<input type="password" readonly autocomplete="off" spellcheck="false" data-setup-secret></label>'+
      '<div class="setup-actions">'+action('copy-token','Copy token')+action('show-token','Show token')+'</div>'+
      '<p>Save this token in the assistant’s private authentication settings before leaving this page.</p></div>' :
      '<p>Use the token you saved in this assistant’s private authentication settings. If it was lost, choose <strong>Replace token</strong> below.</p>')+
      '<p>In a service that supports HTTP or OpenAPI, add a connection with <strong>Bearer token</strong> authentication. Import this store’s OpenAPI URL or use the HTTPS endpoints directly.</p>'+
      (localOnly ? '<p>This register is open on a local address. A hosted assistant needs a shared HTTPS address for this same register. A local assistant can use the URL below from this machine.</p>' : '')+
      '<label class="field"><span>OpenAPI URL</span><input data-setup-schema readonly value="'+esc(location.origin+'/api/v1/openapi.json')+'"></label>'+
      '<div class="setup-actions">'+action('copy-url','Copy URL')+action('copy-handoff','Copy setup instructions')+'</div>'+
      '<details><summary>Using a local MCP assistant?</summary><p><a href="/api/assistant-adapter.zip" download>Download MCP adapter</a>. '+
      'Extract the ZIP on the machine running the assistant and follow the installation guide to install its dependencies. In the assistant’s local stdio MCP settings, use the paths to your installed files. Save the token in the private token file.</p>'+
      '<pre data-setup-mcp>'+esc(mcpConfig(agent))+'</pre><div class="setup-actions">'+action('copy-mcp','Copy MCP configuration')+
      '<a href="/agent-guide" target="_blank" rel="noopener">Adapter installation guide ↗</a></div></details></section>'+
      '<section class="panel setup-panel"><h3>Verify the connection</h3>'+
      '<p>Ask your assistant to run <code>GET /api/v1/capabilities</code> or the MCP tool <code>get_capabilities</code>. '+
      'It should return <code>'+esc(agent.id)+'</code> with the scopes <code>'+esc(scopesFor(agent).join(', '))+'</code>.</p>'+
      '<div class="setup-check" aria-live="polite">'+badge(agent)+'<span>'+
      (agent.verified_at ? 'First authenticated check on '+esc(dateFmt(agent.verified_at,true))+'.' : 'After the assistant runs the check, refresh its status here.')+
      '</span></div>'+action('check','Check connection',agent.verified_at ? 'secondary' : 'primary')+
      '<span data-setup-check-result role="status"></span></section>' : '';
    shell(page, '<div class="setup-actions">'+action('back','← All connections')+'</div>'+
      '<section class="panel setup-panel"><div class="setup-heading"><h2>'+esc(displayName(agent.id))+'</h2>'+badge(agent)+'</div>'+
      '<p>'+esc(accessText(agent))+'</p><small>Client ID <code>'+esc(agent.id)+'</code></small>'+
      (agent.active && !tasks[2].scopes.every(scope=>scopesFor(agent).includes(scope)) ?
        '<p>To submit market evidence, create a connection with <strong>Research purchase quotes</strong> enabled.</p>' : '')+'</section>'+
      ticketPermission+businessPermission+quotePermission+deliveryPanel(page.delivery.find(c=>c.id===agent.id))+config+
      '<section class="panel setup-panel"><h3>Manage token</h3><p>'+
      (agent.active ? 'Replacing the token keeps the same permissions.' : 'This connection is inactive. Issue a replacement to reconnect with its existing permissions.')+
      '</p><div class="setup-actions">'+action('rotate',agent.active ? 'Replace token' : 'Issue replacement')+
      (agent.active ? action('revoke','Revoke access') : '')+'</div><div data-setup-confirm></div></section>');
    if (agent.active && existingToken) page.root.querySelector('[data-setup-secret]').value = existingToken;
  }

  function confirmation(page, operation) {
    const slot = page.root.querySelector('[data-setup-confirm]');
    const revoke = operation === 'revoke';
    slot.innerHTML = '<div class="setup-confirm"><p>'+
      (revoke ? 'Revoke access for '+esc(displayName(page.selected.id))+'? The current token will stop working immediately.' :
       page.selected.active ? 'Replace this token? The old token will stop working immediately. Save the replacement in the assistant.' :
       'Issue a replacement and restore this connection’s permissions?')+'</p><div class="setup-actions">'+
      action('cancel','Cancel')+'<button type="button" class="btn '+(revoke ? 'danger' : 'primary')+
      '" data-setup-action="confirm" data-operation="'+operation+'">'+(revoke ? 'Confirm revocation' : 'Issue replacement')+'</button></div></div>';
    slot.querySelector('button').focus();
  }

  async function update(page, payload, delivery=false) {
    if (!current(page) || page.busy) return;
    page.busy = true;
    page.root.setAttribute('aria-busy','true');
    for (const button of page.root.querySelectorAll('button')) button.disabled = true;
    setMessage(page,'',true);
    setMessage(page,'');
    try {
      const result = await call(delivery ? endpoint+'/instinct-delivery' : endpoint, payload);
      if (!current(page)) return;
      if (delivery) {
        page.delivery = result.clients;
        if (page.selected) detail(page,page.selected); else showList(page);
        setMessage(page, displayName(payload.id)+(payload.url ? ' receiver saved.' : ' receiver disconnected.'));
        return;
      }
      page.delivery = result.instinct_delivery?.clients || [];
      if (payload) {
        page.agents = [...page.agents.filter(agent => agent.id !== result.agent.id), result.agent].sort((a,b)=>a.id.localeCompare(b.id));
        const ticketTask = ticketTasks.find(task => task.command === payload.action);
        if (payload.action !== 'set_quote_creation' && !ticketTask) clearSecret(page);
        detail(page, result.agent, result.token);
        if (payload.action === 'set_quote_creation') setMessage(page, payload.enabled ?
          'Quote creation enabled. Refresh the assistant’s OpenAPI schema or MCP tools to pick up the new operations.' :
          'Permission to open purchase quotes removed.');
        if (ticketTask) setMessage(page, payload.enabled ?
          ticketTask.label+' enabled. Refresh the assistant’s tools and copy the updated group chat instructions.' :
          ticketTask.label+' permission removed.');
        page.root.querySelector('[data-setup-secret], [data-setup-action="back"]')?.focus();
      } else {
        page.agents = result.agents;
        const agent = page.selected && page.agents.find(row => row.id === page.selected.id);
        if (!agent) return showList(page);
        if (agent.revision !== page.selected.revision) clearSecret(page);
        detail(page, agent);
        const statusSlot = page.root.querySelector('[data-setup-check-result]');
        if (statusSlot) {
          statusSlot.textContent = agent.verified_at ? 'The store received the assistant’s authenticated check.' :
            'Still waiting. Check the store URL and token in your assistant, then ask it to run the check again.';
          page.root.querySelector('[data-setup-action="check"]')?.focus();
        }
      }
    } catch (error) {
      if (current(page)) {
        setMessage(page, error.message,true);
        const loading = page.root.querySelector('[data-setup-loading]');
        if (loading) loading.textContent = 'Could not load assistant connections.';
        const retry = page.root.querySelector('[data-setup-retry]');
        if (retry) retry.hidden = false;
      }
    } finally {
      page.busy = false;
      if (current(page)) {
        page.root.removeAttribute('aria-busy');
        for (const button of page.root.querySelectorAll('button')) button.disabled = false;
      }
    }
  }

  function create(page, event) {
    if (event.target.dataset?.setupDelivery) {
      event.preventDefault();
      const form = event.target;
      return update(page,{id:form.dataset.setupDelivery,revision:Number(form.dataset.revision),
        url:form.elements.url.value.trim(),token:form.elements.token.value.trim()},true);
    }
    const form = event.target.closest('[data-setup-create]');
    if (!form) return;
    event.preventDefault();
    const slug = form.elements.name.value.trim().toLowerCase().replace(/\s+/g,'-');
    if (!/^[a-z][a-z0-9-]{0,31}$/.test(slug)) {
      setMessage(page,'Start the name with a letter and use up to 32 letters, digits, spaces or hyphens.',true);
      form.elements.name.focus();
      return;
    }
    const choices = [...form.querySelectorAll('input[name="task"]:checked')].map(field=>field.value);
    const scopes = tasks.filter(task => choices.includes(task.key)).flatMap(task => task.scopes);
    if (!scopes.length) return setMessage(page,'Choose at least one task for this assistant.',true);
    if (page.agents.some(agent=>agent.id === 'assistant:'+slug)) {
      return setMessage(page,'This connection name already exists. Open it under Your connections.',true);
    }
    return update(page, {action:'issue', id:'assistant:'+slug, scopes});
  }

  async function copy(page, text, label, field) {
    try {
      await navigator.clipboard.writeText(text);
      if (current(page)) setMessage(page,label+' copied.');
    } catch {
      if (!current(page)) return;
      if (field) {
        field.focus();
        field.select();
        setMessage(page,'Use your device’s copy command on the selected text.');
      } else {
        const slot = page.root.querySelector('[data-setup-status]');
        slot.innerHTML = '<label class="field"><span>Copy this '+label.toLowerCase()+'</span><textarea readonly rows="5"></textarea></label>';
        const box = slot.querySelector('textarea');
        box.value = text;
        box.focus();
        box.select();
      }
    }
  }

  function click(page, event) {
    const button = event.target.closest('[data-setup-action]');
    if (!button || !current(page) || page.busy) return;
    const op = button.dataset.setupAction;
    const ticketTask = ticketTasks.find(task => task.button === op);
    if (op === 'copy-polling') {
      const client = page.delivery.find(c=>c.id===button.dataset.id);
      if (client) return copy(page,pollingInstructions(client.id),'Polling instructions');
      return;
    }
    if (op === 'clear-receiver') {
      const client = page.delivery.find(c=>c.id===button.dataset.id);
      if (client?.configured) return update(page,{id:client.id,revision:client.revision,url:''},true);
    }
    if (op === 'back') {
      page.selected = null;
      shell(page,'<p data-setup-loading>Loading assistant connections…</p>');
      return update(page);
    }
    if (op === 'manage') {
      const agent = page.agents.find(row => row.id === button.dataset.id);
      if (agent) detail(page, agent);
    } else if (op === 'check' || op === 'retry') {
      return update(page);
    } else if (op === 'business-permission') {
      const agent = page.selected;
      return update(page,{action:'set_business_writer',id:agent.id,revision:agent.revision,
        enabled:!scopesFor(agent).includes('business:write')});
    } else if (op === 'quote-permission') {
      const agent = page.selected;
      return update(page,{action:'set_quote_creation',id:agent.id,revision:agent.revision,
        enabled:!scopesFor(agent).includes('buyins:create')});
    } else if (ticketTask) {
      const agent = page.selected;
      return update(page,{action:ticketTask.command,id:agent.id,revision:agent.revision,
        enabled:!scopesFor(agent).includes(ticketTask.scopes[0])});
    } else if (op === 'copy-ticket-instructions') {
      return copy(page,ticketInstructions(scopesFor(page.selected)),'Group chat instructions');
    } else if (op === 'rotate' || op === 'revoke') {
      confirmation(page, op);
    } else if (op === 'cancel') {
      page.root.querySelector('[data-setup-confirm]').replaceChildren();
    } else if (op === 'confirm') {
      return update(page,{action:button.dataset.operation, id:page.selected.id, revision:page.selected.revision});
    } else if (op === 'show-token') {
      const field = page.root.querySelector('[data-setup-secret]');
      const reveal = field.type === 'password';
      field.type = reveal ? 'text' : 'password';
      button.textContent = reveal ? 'Hide token' : 'Show token';
    } else if (op === 'copy-token' || op === 'copy-url') {
      const secret = op === 'copy-token';
      const field = page.root.querySelector(secret ? '[data-setup-secret]' : '[data-setup-schema]');
      return copy(page,field.value,secret ? 'Token' : 'OpenAPI URL',field);
    } else if (op === 'copy-handoff' || op === 'copy-mcp') {
      const mcp = op === 'copy-mcp';
      return copy(page,mcp ? mcpConfig(page.selected) : handoff(page.selected),mcp ? 'MCP configuration' : 'Setup instructions');
    }
  }

  function unmount() {
    if (!setup) return;
    clearSecret(setup);
    setup = undefined;
  }

  window.mountAssistantSetup = host => {
    if (!host || state.user?.role !== 'owner' || state.demo) return unmount();
    if (setup && setup.owner === state.user.id) {
      if (setup.root.parentNode !== host) host.replaceChildren(setup.root);
      return;
    }
    unmount();
    const root = document.createElement('div');
    root.className = 'assistant-setup';
    const page = setup = {root, owner:state.user.id, agents:[], delivery:[], selected:null, busy:false};
    host.replaceChildren(root);
    shell(page,'<p data-setup-loading>Loading assistant connections…</p>');
    root.addEventListener('submit',event => create(page,event));
    root.addEventListener('click',event => click(page,event));
    return update(page);
  };
  window.unmountAssistantSetup = unmount;
  window.addEventListener('pagehide',unmount);
  window.addEventListener('pageshow',event => {
    if (event.persisted) window.mountAssistantSetup(document.querySelector('[data-assistant-setup]'));
  });
})();

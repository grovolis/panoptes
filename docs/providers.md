# Model providers

Panoptes uses a language model for two jobs: **triage**, which decides whether a problem needs attention, and the **digest**, which writes the daily summary. Each job has its own provider and model, so a small, cheap model can triage while a larger one writes the digest. Nothing is sent to a model until you choose a provider for a job and give it a key, if it needs one. Without one Panoptes still tracks issues and alerts on hard rules, and the digest is a plain list.

## Presets

A preset is a provider's address, how it expects the key to be sent, the models Panoptes suggests and how reliably it returns structured output. They are data in `src/panoptes/model/presets.py`, so adding one is a small contribution.

The **tested** presets are exercised by the maintainer before each release. The others are **community** presets: they follow the provider's own documentation but have not been tried against a real account.

| Preset | Status | Address | Key sent as | Structured output | Suggested models (triage, digest) |
|---|---|---|---|---|---|
| Anthropic | tested | `https://api.anthropic.com` | `x-api-key` | JSON schema | `claude-haiku-5-5`, `claude-sonnet-5-5` |
| OpenAI | tested | `https://api.openai.com/v1` | bearer | JSON schema | `gpt-6-luna`, `gpt-6.1-terra` |
| OpenRouter | tested | `https://openrouter.ai/api/v1` | bearer | JSON schema, where the endpoint behind the model has it | your choice |
| Ollama | tested | `http://localhost:11434/v1` | none | JSON schema | your choice |
| LM Studio | community | `http://localhost:1234/v1` | none | JSON schema | your choice |
| llama.cpp server | community | `http://localhost:8080/v1` | none | JSON schema | your choice |
| vLLM | community | `http://localhost:8000/v1` | none | JSON schema | your choice |
| LocalAI | community | `http://localhost:8080/v1` | none | JSON object | your choice |
| Groq | community | `https://api.groq.com/openai/v1` | bearer | JSON schema | `openai/gpt-oss-20b`, `openai/gpt-oss-120b` |
| DeepSeek | community | `https://api.deepseek.com` | bearer | JSON object | `deepseek-flash`, `deepseek-v4-pro` |
| Together AI | community | `https://api.together.ai/v1` | bearer | JSON schema | your choice |
| Fireworks AI | community | `https://api.fireworks.ai/inference/v1` | bearer | JSON schema | your choice |
| Cerebras | community | `https://api.cerebras.ai/v1` | bearer | JSON schema | `qwen-3.8-27b`, `gpt-oss-120b` |
| Google Gemini | community | `https://generativelanguage.googleapis.com/v1beta/openai/` | bearer | JSON schema | `gemini-3.8-flash` for both |
| xAI | community | `https://api.x.ai/v1` | bearer | JSON schema | `grok-4.7` for both |
| Mistral | community | `https://api.mistral.ai/v1` | bearer | JSON schema | `mistral-small-latest`, `mistral-large-latest` |
| Azure OpenAI | community | yours | `api-key` header | JSON schema | your deployments |
| Custom | community | yours | bearer, if you set a key | prompt only | your choice |

Panoptes asks for the strictest structured output a provider offers: a JSON schema the provider enforces, then a JSON object, then a prompt that asks for JSON. Whatever comes back is validated against the schema before anything is stored, whichever mode was used. You can change the capability for a job if your provider or model behaves differently from its preset. Panoptes does not lower it by itself: a provider that refuses the mode it was asked for is reported as having refused the request, and the capability is yours to change.

A "your choice" model means that the provider's models change often and its documentation names no default, so you enter the model you want. Model names move faster than this page, so check the provider's own list if a suggested name is refused.

### Where the values came from

Addresses, key headers, structured-output support and models were taken from each provider's own documentation when the presets were written (November 2026):

- Anthropic: the models overview and pricing pages on `platform.claude.com`.
- OpenAI: the structured outputs guide and the models page on `developers.openai.com`.
- OpenRouter: the structured outputs page on `openrouter.ai/docs`.
- Groq: the structured outputs page on `console.groq.com/docs`.
- DeepSeek: the API documentation on `api-docs.deepseek.com`.
- Together AI: the JSON mode page on `docs.together.ai`.
- Fireworks AI: the structured responses page on `docs.fireworks.ai`.
- Cerebras: the structured outputs and chat completions reference on `inference-docs.cerebras.ai`.
- Google Gemini: the OpenAI compatibility page on `ai.google.dev`.
- xAI: the structured outputs guide on `docs.x.ai`.
- Mistral: the chat completions reference on `docs.mistral.ai`.
- Azure OpenAI: the structured outputs article on `learn.microsoft.com`.

The local presets use the usual address of each project's server. Their pages were not read for this list, so check a port you changed yourself.

Where a page did not settle a value, the preset takes the cautious one and says so here:

- DeepSeek's page does not mention structured output, so only a JSON object is assumed.
- LocalAI is assumed to offer a JSON object only, and a custom address a prompt only.
- Google Gemini's page shows schema-based output through its examples without naming the setting, and OpenRouter supports it per endpoint rather than per model. Both are listed as JSON schema, and the capability can be lowered for a job.
- OpenAI's page states that structured outputs work with Chat Completions on its recent models but does not list `gpt-6-luna`, the suggested triage model, by name.

## Prices

Spend is worked out from each response's token counts and a price per million tokens. Only Anthropic's prices are built in, because only Anthropic's own pages stated them for the models Panoptes suggests: `claude-haiku-5-5` at $0.10 for input, $0.50 for output, $0.01 for cache reads and $0.125 for cache writes, and `claude-sonnet-5-5` at $2, $10, $0.10 and $2.50. For any other provider or model you enter the price yourself when you want a spending cap, from the provider's pricing page. Local presets cost nothing, whatever price is entered.

## Spending

You can set a monthly cap in US dollars, from $0.01 to $100 000, and a monthly cap in tokens, from 1 000 to 10 000 000 000, either or both. A month is the calendar month in UTC. Each call to a model is counted at what it cost: the provider's own figure when it reports one, otherwise its tokens at the price per million, with input, output, cache reads and cache writes each at their own price. A model whose price has no cache prices has its cache tokens counted at the input price. Spend is kept in whole millionths of a dollar, rounded up.

A dollar cap needs a price for the model triage uses, or a token cap beside it, because without a price Panoptes cannot tell what a call costs. Until it has one, triage runs without the model. With a token cap and no price, the dollar cap counts only the costs the provider reports, after each call. Local presets cost nothing, so a cap never stops them, though a token cap still does.

A request holds at most 200 000 bytes of data, about 50 000 tokens. A stream with more to send in one pass is split into several requests, each reserved and counted on its own; a problem too large for one request even with a single sample is left not assessed, and a hard rule among them still alerts. A local server whose context length is set lower than that may cut the start of a long request.

Before a call is sent it is written down at the most it could cost: every byte of the request counted as a token at the dearer of the input and cache-write prices, and the whole reply the request allows at the output price. Against the token cap it counts as its bytes plus the reply's limit. A call that could take the month past either cap is not sent, and a refused call counts for nothing; a smaller call can still fit, but the pass sends nothing more after a refusal, and the next pass tries again. When the reply arrives the reservation is replaced by what the call cost. A reply that reports no usage keeps its reservation as its cost, so that a cap still binds a server that never says. A call the provider answers with an error status (a refused key, a limit on requests, a request it will not take, an outage) costs nothing, since providers do not bill for those. A call that times out, whether Panoptes gives up, the provider answers 408 or a gateway answers 504, a call whose connection is lost after it was sent, one whose answer cannot be read, and one cut short when Panoptes stops keep their reservation, since the provider may bill for them anyway. Reservations are made one at a time under the database's write lock, so calls made together cannot between them pass a cap.

A provider that reports a cost above the reservation is taken at its word, so spend can go past the cap by what the calls already in flight (at most four) report above their reservations. The cap then blocks every call after them, which is the bound on how far spend can go over.

When the month's spend, reservations included, reaches 80 % of a cap and when it reaches the cap, Panoptes records the event once for that month and that cap, which it also does when you lower a cap to what the month has already spent, and sends the notice for it. Because a refused call is never counted, spend usually stops a little short of the cap, so a call refused by a cap once the month is at 80 % of it or more records that cap as reached too, and the notice is sent, while smaller calls that still fit go on. Once the spend reaches a cap, triage runs without the model: hard rules still alert, issues are still tracked, and the digest is a plain list. It uses the model again at the start of the next month, as soon as you raise the cap or remove it, or when a call settles at less than its reservation and the month falls back below the cap. `GET /api/settings/spend` shows the month's spend and tokens, the caps, the state (`ok`, `warning` or `capped`), what each day of the month cost and, when triage cannot use the model, why.

A pass that names a topic no open problem had also makes one small request to triage's provider and model, the topic tidy-up, which asks whether a new topic is the same problem as another; it is reserved and counted as a triage call of that pass, shows in the run's cost, and is not sent when the gate or a cap would keep triage from sending. Its failure is a sentence in the run's errors, changes no topic and does not mark the model as failing.

The digest makes one request a day, written down and counted against the same caps in the same way, and needs a price for its own model, or a token cap, under a dollar cap just as triage does. When its model cannot be used, for any of the reasons triage cannot, or a cap would be passed, the digest is a plain list of the day's problems instead of a written summary, and says why.

## The digest's effort and length

The digest is one request a day that reads everything notable and writes three short texts, so it may take longer over its answer than triage. Two settings shape it: `digest_effort`, `low`, `medium` (the default) or `high`, how much the model thinks before it answers, and `digest_max_tokens`, the most its answer may hold, 2 048 by default and from 512 to 8 192, which is also what its reservation counts for the answer. Effort is sent to Anthropic only: OpenAI-compatible servers refuse a reasoning effort for a model that does not reason, so it is left out for them. Triage always asks at low effort.

## Addresses from inside a container

`localhost` inside the Panoptes container is the container, not your machine. The local presets start with `localhost` because that is where the servers listen by default, but when Panoptes runs in Docker you will usually change the address to one the container can reach:

- On Docker Desktop and OrbStack, `host.docker.internal` is the machine running Docker, for example `http://host.docker.internal:11434/v1`.
- On Linux, add `extra_hosts: ["host.docker.internal:host-gateway"]` to the `panoptes` service, or use the host's own address on the Docker network or LAN.
- A server in another container on the same Compose network is reached by its service name.

The server has to listen on an address the container can reach, not only on the host's loopback. Ollama needs `OLLAMA_HOST=0.0.0.0` for that. For the local presets and Custom an address may be `http` or `https`, with no user name, password, query or fragment in it. Azure OpenAI and Custom have no address of their own, so one is required for them: for Azure it is your resource's v1 endpoint, `https://<resource>.openai.azure.com/openai/v1/`, and the model is the name of your deployment.

## Keys

A key is **write-only**. You enter it in the settings once; Panoptes seals it with the secret key described in [secrets.md](secrets.md) before it is written, and from then on neither the API, the web app nor the logs will show it again. The settings show only whether a key is set for the provider each job uses. To change a key, enter the new one, and to stop using one, remove it. A key is one line of printable ASCII characters with no spaces, up to 500 of them, and spaces or a line break around it, such as a paste leaves, are trimmed.

A preset's key is sent to the address that preset is set to. The key of a preset whose address is yours to choose (Custom, Azure OpenAI or a local one) is kept for one address alone: the address its jobs use when you store it, or, while no job uses it yet, the address you give with it. Moving a job to another address deletes that key, and you enter it again for the new one, so that a key is never sent to an address it was not given for. For the same reason a provider with an address of its own (Anthropic, OpenAI and the rest of the cloud presets) refuses any other address, and Azure OpenAI takes only an `https` one.

One key is kept for each preset, so triage and the digest on the same provider use the same key. Local presets use none.

When you save a key, Panoptes tries it straight away and says what came back, and **Test key** beside a stored key tries it again. A provider that takes no key, such as a local server, has **Test address** instead. The setup wizard's model step does the same. Each test asks the provider for its list of models, which costs nothing, and looks for the model the job uses. You see one of these answers:

- the provider answered, and the model is one of its models;
- the provider answered, but the model is not one the key can use (Anthropic, which answers for each model), or is not among the models it lists (another server, which may name a model otherwise and still serve it, so this is only a warning);
- the provider refused the key, could not be reached, did not answer in time, is limiting requests, or does not list its models, in which case the key could not be checked.

A test saves nothing, and a key the provider refuses stays stored until you replace or remove it. The stored key is sent only to the address it was saved for, so a test that names another address is refused. One test runs at a time, and `panoptes doctor` makes the same check in the same words.

If the secret key is lost or changed, the provider keys can no longer be opened and are deleted by `reset-2fa`. Enter them again afterwards.

# Free API — cash venda

AEGIS chat-nu API key-nu cash venda. OpenRouter free models undu.

## OpenRouter free (recommended)
1. https://openrouter.ai — sign up (card venda free plan-nu)
2. Keys page-il API key create cheyyu
3. Environment-il set cheyyu (key file-il/code-il idaruth):
   - Windows cmd: `setx OPENROUTER_API_KEY "your-key"` then new terminal
   - PowerShell: `$env:OPENROUTER_API_KEY="your-key"`
   - Linux/mac: `export OPENROUTER_API_KEY="your-key"`
4. AEGIS restart cheyyu. Chat work aakum. Default model `openrouter/free`
   (free models-il ninnu auto select). Vere free model venamenkil
   `OPENROUTER_MODEL=<model-id>:free` set cheyyu.

## Honest limits (checked Dec 2026, change aakam)
- Free models (`:free`): **20 requests/minute, 50 requests/day**
- $10 credits oru thavana vaangiyaal 1,000/day (optional, venda enkil venda)
- Daily reset midnight UTC. Failed calls-um count aakam.
- Free model list maarum; model poyal `openrouter/free` router use cheyyu.
- Chat text provider-kku pokum. Secret data hosted provider-kku ayakkilla
  (gateway block cheyyum). Memory-um chat context aayi pokum — ath orkkuka.

## Any OpenAI-compatible provider
Settings > Add provider, allenkil env:
`AEGIS_API_KEY`, `AEGIS_BASE_URL` (https://...), `AEGIS_MODEL`.
Key env-il mathram; AEGIS key store cheyyilla.

## No key?
Local llama.cpp model port 9931-il undenkil ath fallback aayi work aakum.
Randume illenkil chat clear error tharum, /help-um skill cards-um work aakum.

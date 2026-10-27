# Guardrails with NVIDIA NeMo Guardrails / NemoGuard NIMs (plan – nothing deployed)
LiteLLM supports guardrails in `config.yaml` (`guardrails:` list, modes pre_call / post_call / during_call).

## What L40s-BOT would deploy (NVAIE licensed, on gpu-0/gpu-1, NIM Operator, namespace e.g. `nemo-guardrails`)
| Component | Image (NGC) | GPU | Purpose |
|---|---|---|---|
| Llama 3.1 NemoGuard 8B **ContentSafety** NIM | nvcr.io/nim/nvidia/llama-3.1-nemoguard-8b-content-safety | 1× L40S | input/output safety (Aegis 2.0 taxonomy) |
| Llama 3.1 NemoGuard 8B **TopicControl** NIM | nvcr.io/nim/nvidia/llama-3.1-nemoguard-8b-topic-control | 1× L40S | keep conversations on topic |
| NemoGuard **JailbreakDetect** NIM | nvcr.io/nim/nvidia/nemoguard-jailbreak-detect | small / shared | jailbreak classifier |
| **NeMo Guardrails** microservice | nvcr.io/nvidia/nemo-microservices/guardrails (CPU) | none | OpenAI-compatible rails server using the NIMs above |
Needs: NGC API key secret, PVC for model cache, KServe/NIMService objects, Service names reachable from llm-gateway.

## LiteLLM wiring (after deployment, via the -deploy repo)
```yaml
guardrails:
  - guardrail_name: nemo-content-safety
    litellm_params:
      guardrail: generic_guardrail_api   # this LiteLLM build has no native NeMo provider
      mode: [pre_call, post_call]
      api_base: http://nemo-guardrails.nemo-guardrails.svc:7331
      default_on: true
```
This fork has no built-in NeMo/NemoGuard provider: use `generic_guardrail_api` if the request/response contract fits, otherwise a
small custom guardrail class (`guardrail: custom_guardrail.NemoGuard`) calling the Guardrails microservice `/v1/guardrail/checks`. Then add the namespace to `litellm-egress`.
Alternative/extra: Presidio for PII masking (LiteLLM built-in `presidio` guardrail), TrustyAI guardrails in OpenShift AI.

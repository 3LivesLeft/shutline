# Reply triage: rules compared with two small models

**Shutline uses rules only.** On emails nobody had tuned for, the rules made fewer wrong "completed" suggestions than either model. They also need no extra memory. Neither model has been measured on a Raspberry Pi.

## Results

Every email is synthetic, written for this test in English. None came from a broker. The 40 "unseen" emails were written after the rules and the model prompt were fixed, then scored once. Sixteen of them only look like a completed request.

| Unseen set (40 emails) | Correct | False completed | Expected quote, when correct | Median time | Server peak memory |
| --- | --- | --- | --- | --- | --- |
| Rules | 32 | 1 | 18 of 18 | 0.1 ms | None |
| Qwen3-0.6B, Q4_K_M, thinking off | 27 | 7 | 19 of 19 | 690 ms | 984 MiB |
| SmolLM2-360M-Instruct, Q4_K_M | 16 | 2 | 3 of 3 | 514 ms | 470 MiB |
| Rules, then Qwen3 when they abstain | 35 | 1 | 21 of 21 | 601 ms | 984 MiB |

"False completed" means suggesting Deleted, Suppressed or No data held when the email does not say so. In the combined row, completed outcomes from the model are ignored. Its time covers all 40 emails, including those the rules answered.

Times and memory come from a 4-core cloud Xeon (x86). **They do not predict Pi performance.** The Pi 4 has slower cores and less memory bandwidth, so expect the models to be much slower there.

### What the numbers do not show

- The first rules looked perfect on the emails used to write them. On the next unseen set they got 16 of 40 right, with 8 false completions (Qwen3: 27 and 6). The rules were then rebuilt to accept only sentences that fit a known form completely.
- The one false completion in the table has since been fixed. The rules now score 33 of 40 on that set, which is no longer an unseen result.
- 40 synthetic emails is a small sample. Real broker wording will differ, so expect more "no clear outcome" results.
- Each model used the same prompt with eight worked examples, the best of three prompts tried. Another prompt or a fine-tuned model could do better.

## Why no model ships

Used alone, Qwen3 is too willing to call a request complete. Used only when the rules abstain, it added three correct suggestions in 40 for about 1 GiB of memory. Its benefit has to be shown on real replies, and its cost on a Pi, before it is worth adding.

If a model is added later, it should run as a separate process with no internet access, see only the reply text, choose from numbered sentences so that it cannot invent a quote, and never suggest a completed outcome by itself. The test script already works this way, apart from isolating the server process.

## How the rules decide

1. Remove the quoted original message and hidden HTML text.
2. Suggest Deleted, Suppressed or No data held only if a whole sentence fits a known form. "We have deleted your data" fits. "We have deleted some of your data" does not.
3. Abstain if another sentence suggests unfinished work, retained data or a refusal.
4. Treat a request for details inside an automatic acknowledgement as an acknowledgement, and tell the user that the reply mentions details. Treat it as "Action needed" if the request cannot go ahead without them.

## Repeat the test

Rules:

```sh
python3 tests/eval_triage.py --split blind
```

A model, using `llama-server` from [llama.cpp](https://github.com/ggml-org/llama.cpp) and a GGUF file you have downloaded:

```sh
llama-server -m model.gguf --host 127.0.0.1 --port 8080 -c 4096 -np 1 -t 4 --jinja --cache-ram 0 --no-repack -ub 128 -b 128 &
python3 tests/eval_triage.py --server http://127.0.0.1:8080 --pid $! --split blind
```

Add `--hybrid` for the combined row. The models tested were Docker's `ai/qwen3:0.6B-Q4_K_M` and `ai/smollm2:360M-Q4_K_M`.

## Still to measure on a Pi 4

- Matching, suggestions and the batch queue with a real mailbox.
- Model time and memory while Home Assistant and Ito are running, including whether either slows down. Home Assistant OS has no general shell for `llama-server`, so this needs a container or a separate 64-bit Linux boot. A separate boot leaves out the load from Home Assistant.

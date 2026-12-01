# Qwen3 embedding tokenizer

`qwen3_embedding_8b_tokenizer.json.gz` contains the unmodified tokenizer
from Qwen/Qwen3-Embedding-8B at revision
`1d8ad4ca9b3dd8059ad90a75d4983776a23d44af`. The source publishes it under
the Apache License 2.0, also available in the repository root. The gzip
wrapper can be reproduced with `gzip -n -9 -c tokenizer.json`.
[Upstream tokenizer and license](https://huggingface.co/Qwen/Qwen3-Embedding-8B/tree/1d8ad4ca9b3dd8059ad90a75d4983776a23d44af).

# D123 processing tokenizer

`o200k_base.tiktoken.gz` contains the merge ranks from the URL pinned by
`tiktoken` 0.12.0. The decompressed SHA-256 is
`446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d`.
Reproduce the wrapper with `gzip -n -9 -c o200k_base.tiktoken`. The server
image includes the data in `src/` and verifies it before building the
encoder. The split pattern is from the MIT-licensed tiktoken distribution.
See [the upstream constructor](https://github.com/openai/tiktoken/blob/0.12.0/tiktoken_ext/openai_public.py)
and [its license](tiktoken-LICENSE.txt).

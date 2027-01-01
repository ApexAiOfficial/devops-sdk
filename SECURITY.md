# Security

## Reporting a vulnerability

Please report security problems privately, by email to support@apexaiofficial.com. Do not open a
public issue for a vulnerability.

Include what you found, how to reproduce it, and the SDK version or commit. We aim to acknowledge
reports within a few days.

## What the SDK promises

- **No secret is echoed.** Adapters copy only closed words and identifiers into observations; the
  Telegram sink never logs or returns its token; settings errors name the setting, never its value.
- **Secrets come from owner-only files**, read when needed: a regular file, not a link, owned by
  the running user, with no group or other permission bits.
- **Bounded I/O.** Every network read is capped in size, and one deadline covers the whole exchange:
  connecting, TLS, sending, and the answer's headers and body, however slowly they arrive. The one
  wait it does not cover is the Telegram sink's name lookup, because the system's resolver takes no
  timeout. Every file read is capped in size (not in time) and refuses a symbolic link.
- **Numbers are checked at the edge.** The status-file reader and the host contract refuse a number
  that is not finite. The contract also refuses a revision, a count or a duration beyond 64 bits, and a
  date that does not exist.
- **No runtime dependencies** beyond the Python standard library.

## Scope

This repository covers the SDK only. The ApexAi DevOps engine is a separate, proprietary product that
runs only in environments ApexAi operates and is not distributed; report a vulnerability in DevOps
itself the same way, by email to support@apexaiofficial.com.

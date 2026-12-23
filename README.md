# nasb-watch

Finds new website names that look like Egyptian banks, wallets and government services. It reads them from public certificate logs, scores them, and keeps them in a local list for a person to review.

Every website that uses https needs a certificate, and browsers only accept certificates that are written to public logs. So a fake `instapay-login` site usually shows up there when it is set up.

> **Status: v0.1.0, alpha.** It works and is tested, but nobody has measured how many fake sites it misses.

## What it does

1. **`scan`** reads the newest names from a certificate log. It remembers where it stopped, and it says what share of the log it read.
2. **`search`** asks [crt.sh](https://crt.sh) for names with a brand word in them. This covers all logs, but it is slow.
3. **`enrich`** looks up when each domain was registered, from its registry (RDAP).
4. **`review`** and **`mark`** are for you: look at each hit and mark it as suspicious or clean, with a note.
5. **`export`** writes the ones you marked as suspicious, as CSV, JSON and STIX 2.1. Everything else stays out.

It is passive. It never opens, resolves or scans a name it finds. The code refuses to connect to any address that is not a certificate log, crt.sh or a domain registry.

It uses [egy-ioc](https://github.com/omarelweeshy/egy-ioc) to decide whether a name looks like one of its Egyptian brands.

## Install

You need [uv](https://docs.astral.sh/uv/) and git. Python 3.11 or newer.

```bash
git clone https://github.com/omarelweeshy/nasb-watch && cd nasb-watch
uv sync
uv run nasb-watch --help
```

No keys, no accounts and no paid services.

## Use

```bash
uv run nasb-watch scan                          # up to 1,500 tiles or 5 minutes
uv run nasb-watch scan --tiles 12000 --minutes 10   # about 75 MB
uv run nasb-watch logs                          # other logs you can read with --log
uv run nasb-watch search instapay fawry         # slow, 20 seconds between words
uv run nasb-watch enrich                        # registration dates
uv run nasb-watch review --min-score 40
uv run nasb-watch mark "shop[.]test" suspicious --note "copies the InstaPay name, two days old"
uv run nasb-watch export
```

A tile holds 256 certificates and is about 6 KB. Be polite to the logs: `scan` uses 4 connections, and it slows down when a log asks for it.

Hits are kept in `data/nasb-watch.sqlite`. Use `--data` or `NASB_WATCH_DATA` for another folder.

One hit in `review` looks like this (an invented name):

```
instapay-login-eg[.]test  score 85 (high), InstaPay, new
  Why: contains a name of InstaPay; also says "login"; also says "eg"; registered 2 days before the certificate
  Names: instapay-login-eg[.]test, www[.]instapay-login-eg[.]test
  First certificate seen: 2026-12-20. Registered: 2026-12-18
```

## How the score works

| Sign | Points |
|---|---|
| A real domain written inside another one: `web.vodafone.com.eg.shop.test` | 60 |
| Letters that look alike: `1nstapay.test`, or a Cyrillic letter | 50 |
| One letter away: `instapey.test` | 30 |
| Contains the brand name: `fawry-recipes.test` | 30 |
| A short name as a whole word: `nbe-login.test` | 10 |
| Also a word like login, verify, cash, wallet, otp or prize | +20 |
| Also a word for Egypt | +15 |
| On a free host | +10 |
| Registered at most 30 days before the certificate | +20 |
| InstaPay on a `.ph` domain, because the Philippines has its own InstaPay | -20 |

60 and up is high, 40 to 59 is medium. The points only decide what to look at first. They are not a probability.

Short names (NBE, CIB, BDC, IPN, QNB, CBE) are common in other words and companies. They only count with a second sign: a word like login, or a word for Egypt.

Sites of known real owners are skipped, such as Vodafone, Orange and Etisalat in other countries. The list is in [known.py](src/nasb_watch/known.py). Each site on it is listed in Wikidata as an official website.

## A real run

@@RUN@@

## Review the hits

A hit is a name that looks like a brand. It is not proof of a scam. It can be a reseller, a fan page, a company with the same name, or a test site.

- **Don't open the site.** Not in a private window either.
- Look at the reasons, the other names and the registration date first.
- Search for the name on [urlscan.io](https://urlscan.io) to see if someone else already scanned it. A new scan there can be public, and it tells the site that someone is looking.
- A real domain in front of another one, like `web.vodafone.com.eg.shop.test`, is not always phishing. Some people use such names to get free mobile internet.
- Write a note that explains your decision to someone else.
- Report real cases to the brand, the registrar or [Google Safe Browsing](https://safebrowsing.google.com/safebrowsing/report_phish/).

In the STIX file each site is an indicator of type `anomalous-activity`, not `malicious-activity`, because a name alone does not prove a crime. The pattern lists only the names seen in certificates, not the whole domain.

## Limits

- **It sees a sample.** One log gets tens of millions of entries a day. A short run reads a small part of one day of one log, and it skips what came before. No single log holds every certificate.
- **It only reads logs with "names tiles".** That is an extra that some operators publish: Let's Encrypt, Geomys, IPng (Gouda), e-Szigno, GoDaddy and HARICA. Google, TrustAsia and IPng (Halloumi) do not.
- **It can't see names behind a wildcard certificate.** Free hosts such as Vercel often use one certificate for all their sites, so a fake site there leaves no trace in the logs.
- **Vodafone, Etisalat, Orange and InstaPay are names in other countries too.** Many hits have nothing to do with Egypt.
- **It needs a brand word in the name.** A fake bank page on `random-word.test` is not found.
- **It knows 16 Egyptian brands**, the ones in egy-ioc with a confirmed domain.
- **crt.sh is often busy.** It can fail or answer with only a part. The tool says so when the brand's own site is missing from the answer.
- **Many country endings have no RDAP service**, `.eg` included. Then there is no registration date.
- Sites are grouped by an estimate of the registered domain, not by the full Public Suffix List.
- The logs' signatures are not checked. This is for finding leads, not evidence.

## Security

See [SECURITY.md](SECURITY.md) for what it connects to, what others can see, and how it treats untrusted names.

## Development

```bash
uv sync
uv run ruff format --check . && uv run ruff check . && uv run pyright && uv run pytest
```

132 tests. They need no network and use reserved names like `.test`. GitHub runs them on Python 3.11 and 3.13.

## License

Apache-2.0. See [LICENSE](LICENSE).

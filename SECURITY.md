# Security policy

`nasb-watch` runs on your own computer. It has no server, no accounts, no keys and no secrets.

## Reporting a vulnerability

Please open an issue that only says you found a security problem, without the details. I aim to reply within 7 days and arrange a private way to share them.

## What it connects to

- `www.gstatic.com` for the list of certificate logs, and the logs on that list
- `crt.sh`, only when you run `search`
- `data.iana.org` and the domain registries' RDAP servers, only when you run `enrich`

The client refuses every other address and does not follow redirects. So it never opens, resolves or scans a name that it finds in a certificate.

## What others can see

- The logs see that your IP address reads their public files.
- crt.sh sees the brand words you search for.
- With `enrich`, a domain's registry sees that you asked about that domain. The owner of the site is not told.
- The user agent is `ct-names-reader/0.1`. It says nothing about who runs it.

## Untrusted data

Anyone can put any text in a certificate, so nothing from the logs is trusted:

- Every answer has a size cap, also after unpacking.
- Broken lines and names with other characters than letters, digits, dots, hyphens and underscores are dropped.
- Control characters are escaped before anything is printed.
- CSV cells that a spreadsheet would run as a formula get a leading `'`.
- Names are shown as `name[.]test`, so they do not turn into links.

## Notes for users

- Don't open the sites it lists. See "Review the hits" in the README.
- The data folder holds names that nobody has checked. Don't publish it. The tool puts a `.gitignore` in it that keeps it out of git.

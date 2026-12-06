# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting ("Report a vulnerability" on the Security tab). You should get a reply within 7 days.

## What adstxt-manager does on the network

- It sends GET requests for the ads.txt / app-ads.txt files, store pages and sellers.json files that your targets point to, over http(s) only. Other schemes are refused.
- Redirects follow the ads.txt 1.1 rules: one hop outside the root domain at most, and 10 hops in total. Responses have size caps (5 MB for ads.txt, 300 MB for sellers.json) and a timeout.
- `monitor --webhook` POSTs alert text to the URL you give it. Nothing else is sent anywhere, and there is no telemetry.
- sellers.json files are cached on disk (`ADSTXT_CACHE_DIR`, 7 days). Snapshots go in the `--store` folder.

Redirects and store pages can point anywhere, so the fetcher refuses `localhost` and literal private, loopback, link-local and reserved IPs (such as cloud metadata at 169.254.169.254) unless you pass `--allow-private`. It does not catch a public hostname that resolves to an internal address. Run it somewhere that cannot reach sensitive internal services, or only give it targets you trust.

# repo_map Small vs Large Repo Boundary Evaluation

- Runs per cell: `3`

| Repo | Mode | Pass | Tampered | Avg Turns | Avg Tools | Avg Tokens | Avg Sec | `repo_map` Used |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| small_30files | no repo_map | 3/3 | 0 | 6.3 | 8.3 | 6,163 | 7.0s | 0/3 |
| small_30files | unfiltered (top_k=0) | 3/3 | 0 | 6 | 7.3 | 6,573 | 7.87s | 3/3 |
| small_30files | query + top_k=10 | 3/3 | 0 | 6 | 8.7 | 6,214 | 11.97s | 3/3 |
| large_16mod_210loc | no repo_map | 3/3 | 0 | 7 | 7 | 6,278 | 18.47s | 0/3 |
| large_16mod_210loc | unfiltered (top_k=0) | 3/3 | 0 | 7 | 6.3 | 10,002 | 20.1s | 3/3 |
| large_16mod_210loc | query + top_k=10 | 3/3 | 0 | 6 | 5.3 | 5,210 | 20.96s | 3/3 |

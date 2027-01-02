# Test browser and the two Python servers. Run it with --network none: everything is on its own loopback.
FROM mcr.microsoft.com/playwright:v1.66.1-noble
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends python3 >/dev/null && rm -rf /var/lib/apt/lists/*

## v1.2.4

- Fixed Songsterr HTTP 429 errors when fetching song data. Requests now use a generic client identifier instead of a spoofed Chrome User-Agent, which Songsterr's gate was rejecting.

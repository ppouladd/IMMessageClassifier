Help the user add a new classification hint. Do the following:

1. Ask the user what kind of content they want to classify differently — what does it look like, what URLs or keywords are involved?
2. Ask which top-level bucket and sub-bucket it should go into
3. Make two changes:
   a. Pre-seed the sub-bucket if it doesn't exist yet:
      `classify taxonomy-add --top <TopLevel> --sub "<Sub Bucket>"`
   b. Append a clear bullet-point rule to `data/hints.txt` following the existing format, e.g.:
      `- GitHub links and open source repositories should be classified as Technical > Open Source`
4. Show the user the updated hints file with `classify hints`
5. Remind them to run `classify reclassify` if they want existing messages re-evaluated with the new hint

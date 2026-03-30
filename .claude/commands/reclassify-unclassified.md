Do the following:

1. Run `classify stats` to find all buckets that have an "Unclassified" sub-bucket and show the user the counts
2. Ask the user if they want to proceed and whether they want a cost cap (suggest $2.00 as a sensible default)
3. Run `classify reclassify --sub Unclassified` with the agreed cost cap, e.g.:
   `classify reclassify --sub Unclassified --max-cost 2.00`
4. After completion, show the updated stats with `classify stats`

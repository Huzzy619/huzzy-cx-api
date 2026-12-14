"""Daily AI insights (AK10): find what changed yesterday, explain it, and
deliver it to the people who may see it.

``detectors`` find candidates deterministically; ``scoring`` ranks and caps
them; ``narrative`` has a model write each card from the detector's figures
and evidence; ``pipeline`` stores the digest; ``delivery`` sends it.
"""

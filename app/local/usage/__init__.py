"""What the engine used its AI models for, how much, and within which limits (docs/usage.md).

    features   what a call was for, named by the caller in one list
    meter      the one place that measures a call, and the providers wrapped in it
    rates      what a model's tokens cost
    ledger     the queue and the writer of the rows, and the question whether a limit is passed
    store      the tables
    report     the figures a person reads
"""

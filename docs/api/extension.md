# stacsdm4py.extension

`SdmExtension` has one property for each `sdm:` field, named as the field without its prefix. What each field holds
is in `FIELDS` below and, in full, in the [specification](https://oceanmetrics.io/stac-sdm/).

::: stacsdm4py.extension
    options:
      show_if_no_docstring: true
      members:
        - FIELDS
        - SdmExtension
        - ItemSdmExtension
        - CollectionSdmExtension
        - AssetSdmExtension
        - ItemAssetsSdmExtension
        - SummariesSdmExtension
        - SdmExtensionHooks
        - register_hooks
        - Taxon
        - Predictor
        - Importance
        - Aggregation
        - Metric
        - Evaluation
        - Area
        - Reviewer
        - Review
        - SpatialKey

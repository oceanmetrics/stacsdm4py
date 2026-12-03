# API reference

One page per module, with the public names in the order of the source. The names most code needs are also at the top
level, so `import stacsdm4py as sdm` and `sdm.describe(...)`, `sdm.to_cog(...)`, `sdm.validate(...)` work without
naming the module.

| Module | Holds |
|---|---|
| [`stacsdm4py.describe`](describe.md) | the `sdm:` block and its builders; `from_rmms`, `from_enmeval`, `from_odmap` |
| [`stacsdm4py.convert`](convert.md) | COG, GeoParquet, PMTiles, keyed Parquet |
| [`stacsdm4py.assemble`](assemble.md) | Items, Collections, Catalogs, the item index |
| [`stacsdm4py.validate`](validate.md) | `validate`, `validate_tree`, `validate_diagnostics`, the result classes |
| [`stacsdm4py.publish`](publish.md) | `publish` and the hosted API's calls |
| [`stacsdm4py.harvest`](harvest.md) | `harvest` and the ledger |
| [`stacsdm4py.diagnostics`](diagnostics.md) | the diagnostics bundle and diagnostic assets |
| [`stacsdm4py.odmap`](odmap.md) | reading, checking and drafting ODMAP protocols |
| [`stacsdm4py.extension`](extension.md) | `SdmExtension`, the pystac extension class |

## Package

::: stacsdm4py
    options:
      members:
        - SDM_1_1_0
        - SDM_1_0_0
        - SDM_1_0_0_ALIAS
        - DIAGNOSTICS_1_1_0
        - MissingExtra
      show_if_no_docstring: true
      heading_level: 3

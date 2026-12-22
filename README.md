# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/writeitai/remember-stack/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                                                           |    Stmts |     Miss |   Branch |   BrPart |     Cover |   Missing |
|----------------------------------------------------------------------------------------------- | -------: | -------: | -------: | -------: | --------: | --------: |
| src/remember/\_\_init\_\_.py                                                                   |       99 |        5 |        0 |        0 |     94.9% |   103-107 |
| src/remember/\_\_main\_\_.py                                                                   |        5 |        5 |        2 |        0 |      0.0% |      3-10 |
| src/remember/\_timestamps.py                                                                   |       31 |        4 |        4 |        0 |     88.6% |22-23, 37-38 |
| src/remember/account\_types.py                                                                 |       28 |        0 |        0 |        0 |    100.0% |           |
| src/remember/cli.py                                                                            |     1325 |       93 |      368 |       42 |     91.2% |142, 227-239, 258, 277-\>279, 285, 305-309, 374-\>exit, 377-\>381, 386-393, 403-405, 411-418, 442, 452-\>454, 478, 484, 509-511, 519, 522, 529, 557, 616, 636, 701, 716-717, 739-741, 764-773, 775, 786, 800-801, 818-819, 838-839, 845-846, 854, 1026, 1030-1031, 1069-\>1073, 1164-1165, 1174, 1208-1209, 1223-1224, 1257, 1375, 1439, 1477, 1492-\>1494, 1513, 1532-1535, 1593, 1613, 1657-\>1662, 1684, 1695-1697, 1712-1714, 1746-1754, 1839, 1881, 1893, 3068-3072 |
| src/remember/cli\_output.py                                                                    |       32 |        0 |        2 |        0 |    100.0% |           |
| src/remember/client.py                                                                         |     1029 |       64 |      364 |       54 |     91.2% |294, 355-356, 362-363, 391, 393, 395, 397, 426, 457, 468-470, 502, 523, 545, 566, 592, 645, 676-\>678, 679, 681, 685, 716, 724-726, 963, 1021, 1031, 1045, 1121, 1168, 1182, 1185, 1212, 1322, 1890, 1953, 1989-\>1993, 2072-\>2074, 2118-2119, 2213, 2220, 2222, 2225, 2258, 2280, 2323, 2428, 2473, 2489, 2491, 2493-\>2495, 2577-\>2579, 2579-\>2581, 2686, 2723, 2756-2757, 2771, 2792-2793, 2879, 2932-\>2934, 2935-2936, 2954, 2960 |
| src/remember/connection.py                                                                     |      194 |        9 |       48 |        5 |     94.2% |108, 110, 288, 350, 369-370, 372-\>374, 409, 412-413 |
| src/remember/credentials.py                                                                    |      207 |       35 |       46 |       13 |     77.9% |67-69, 110, 118, 120, 161-164, 165-\>174, 168-169, 181, 234, 236, 249-\>exit, 258, 275-277, 283-286, 293, 308, 318-320, 340-348, 385-386 |
| src/remember/errors.py                                                                         |       87 |        0 |       16 |        0 |    100.0% |           |
| src/remember/http\_routes.py                                                                   |        5 |        0 |        0 |        0 |    100.0% |           |
| src/remember/issuer.py                                                                         |      261 |       32 |       56 |       11 |     86.4% |117-\>124, 126, 146, 157-158, 179-180, 204, 215, 296, 306, 384-385, 389, 394-395, 425, 435-438, 447, 451, 465-466, 470, 475, 488-489, 524-527 |
| src/remember/large\_upload.py                                                                  |      263 |       10 |       64 |        5 |     95.4% |83, 137, 248, 327-328, 413, 455, 464, 558-559 |
| src/remember/login.py                                                                          |      215 |       23 |       62 |        8 |     88.8% |75-80, 144-\>148, 227-228, 233-234, 253-254, 276, 283, 294-295, 318, 324, 348-\>354, 350, 366-368, 370, 377-379 |
| src/remember/mcp\_bridge.py                                                                    |      241 |       24 |       94 |       18 |     87.5% |99, 102-106, 108-115, 140, 196, 199-\>201, 202-\>204, 254, 297, 312, 316, 321-\>exit, 338-339, 349, 373-\>375, 379, 382-\>exit, 389-390, 394-\>393, 403, 420, 423, 428, 435-436 |
| src/remember/mcp\_engine.py                                                                    |      207 |       10 |       54 |        8 |     93.1% |347, 390, 396, 398, 423, 428, 433, 459, 462-463 |
| src/remember/mcp\_http.py                                                                      |      210 |       31 |       46 |        7 |     85.2% |83, 105, 139, 171-172, 177-179, 235-236, 242-243, 251-254, 256-264, 314-315, 365-375, 386-398 |
| src/remember/mcp\_tools/\_\_init\_\_.py                                                        |       53 |        0 |        0 |        0 |    100.0% |           |
| src/remember/mcp\_tools/\_definitions.py                                                       |      147 |        0 |        8 |        0 |    100.0% |           |
| src/remember/mcp\_tools/\_documents.py                                                         |       46 |        1 |        6 |        1 |     96.2% |       117 |
| src/remember/mcp\_tools/\_errors.py                                                            |      104 |        3 |       48 |        3 |     96.1% |200, 210, 221 |
| src/remember/mcp\_tools/\_identity.py                                                          |       85 |       11 |       20 |        5 |     84.8% |64, 82, 104, 110, 115-121, 126-127, 129, 151 |
| src/remember/mcp\_tools/\_memory.py                                                            |      406 |       43 |      144 |       25 |     86.5% |110, 112-120, 123, 211, 263, 363, 404, 628, 657, 724, 745, 761, 796-797, 813, 927-928, 989, 1004-1007, 1024, 1038, 1056-1057, 1067, 1078, 1089, 1179, 1204, 1324, 1328, 1332, 1346 |
| src/remember/mcp\_tools/\_query.py                                                             |       95 |        5 |       56 |        6 |     92.7% |37, 42, 55, 112-\>133, 126, 193 |
| src/remember/mcp\_tools/\_references.py                                                        |       48 |        4 |        8 |        2 |     89.3% |94, 117-120, 123 |
| src/remember/mcp\_tools/\_sections.py                                                          |       47 |        4 |        8 |        2 |     89.1% |81, 99-102, 105 |
| src/remember/mcp\_tools/\_tags.py                                                              |      113 |        6 |       30 |        3 |     93.7% |76, 78, 90, 110, 194-195 |
| src/remember/mcp\_tools/\_validate.py                                                          |       86 |        6 |       32 |        5 |     90.7% |52, 63, 117-118, 122, 132 |
| src/remember/mime.py                                                                           |       10 |        0 |        2 |        0 |    100.0% |           |
| src/remember/models.py                                                                         |     1109 |       15 |       70 |        6 |     97.5% |40, 90-93, 635, 1509-1511, 1668-1670, 1750, 1946, 1948 |
| src/remember/mount.py                                                                          |      277 |        9 |       68 |        4 |     96.2% |111-112, 134-135, 141, 370, 373-\>375, 455-456, 462 |
| src/remember/query\_sandbox/\_\_init\_\_.py                                                    |        0 |        0 |        0 |        0 |    100.0% |           |
| src/remember/query\_sandbox/errors.py                                                          |       35 |        0 |        0 |        0 |    100.0% |           |
| src/remember/query\_sandbox/result.py                                                          |       70 |        0 |        0 |        0 |    100.0% |           |
| src/remember/retrieval.py                                                                      |       29 |        0 |        4 |        0 |    100.0% |           |
| src/remember/setup.py                                                                          |      427 |       39 |      142 |       11 |     90.2% |154-159, 322-324, 418-\>420, 431, 440-441, 453-458, 486-487, 490, 512-513, 515-516, 582-583, 587-588, 716-725, 768-769, 775, 891-892 |
| src/rememberstack/\_\_init\_\_.py                                                              |        9 |        5 |        0 |        0 |     44.4% |      8-12 |
| src/rememberstack/adapters/\_\_init\_\_.py                                                     |       58 |       12 |       14 |        6 |     75.0% |105-109, 115-117, 119-123, 125-129, 131-133, 135-137 |
| src/rememberstack/adapters/bounded\_postgres\_read.py                                          |       86 |        7 |       26 |        8 |     86.6% |27, 29, 48-\>50, 83, 135, 145, 162, 175 |
| src/rememberstack/adapters/codex\_subscription.py                                              |      196 |       23 |       60 |       12 |     85.5% |80, 82, 84, 86, 185, 245, 248, 318, 349-350, 357-358, 366-\>370, 383, 420-426, 438, 449, 453 |
| src/rememberstack/adapters/codex\_writer.py                                                    |       82 |        3 |       20 |        3 |     94.1% |178, 209, 221 |
| src/rememberstack/adapters/converters/\_\_init\_\_.py                                          |       75 |        2 |       16 |        2 |     95.6% |    48, 67 |
| src/rememberstack/adapters/converters/card.py                                                  |        5 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/converters/dataset.py                                               |      156 |        6 |       14 |        3 |     94.7% |82, 108, 234, 265-266, 283 |
| src/rememberstack/adapters/converters/email\_message.py                                        |       98 |        9 |       20 |        3 |     89.8% |57, 124-125, 127, 134-135, 168-169, 170-\>174, 172 |
| src/rememberstack/adapters/converters/image\_ocr\_description.py                               |      561 |       37 |      168 |       24 |     91.4% |192, 202, 213, 273-\>exit, 573, 643-644, 683-684, 691, 818, 892, 904, 944, 952, 962, 967, 990, 993, 1011, 1014, 1017, 1020-1028, 1071, 1085, 1115-\>1118, 1158-\>1160, 1288, 1308-1309, 1313, 1320-1321, 1325 |
| src/rememberstack/adapters/converters/image\_png.py                                            |      162 |      125 |       54 |        1 |     19.4% |149-255, 265-285, 297-310, 320-325, 333-346, 351-385, 389 |
| src/rememberstack/adapters/converters/libreoffice.py                                           |       39 |        7 |        4 |        0 |     79.1% |29, 76-77, 84-90 |
| src/rememberstack/adapters/converters/markitdown.py                                            |       43 |        2 |        2 |        0 |     95.6% |     67-68 |
| src/rememberstack/adapters/converters/mistral\_ocr.py                                          |      439 |       38 |      164 |       26 |     88.1% |155, 167, 206-211, 354, 389, 398-\>410, 413-414, 486, 506-508, 532, 538, 546-547, 549-552, 739-\>742, 809, 826, 829, 854, 859-860, 867-\>869, 899, 904, 928, 938, 941-942, 944-945, 974-\>973, 976-\>975, 997-999 |
| src/rememberstack/adapters/converters/notebook.py                                              |       84 |        5 |       30 |        7 |     89.5% |43, 68, 130, 133-\>131, 135-\>131, 137, 143-\>142, 145 |
| src/rememberstack/adapters/converters/office.py                                                |      181 |       11 |       36 |        6 |     92.2% |106, 112, 239-\>241, 249, 268, 272, 308-309, 341-343, 345 |
| src/rememberstack/adapters/converters/pdf.py                                                   |      233 |       24 |       56 |       12 |     86.9% |85, 103, 108, 179-180, 184-185, 189, 196, 198, 237-239, 259, 270, 300-\>302, 328-330, 359, 398-399, 409-410, 456 |
| src/rememberstack/adapters/converters/profile.py                                               |      193 |        4 |       66 |        3 |     97.3% |183-\>185, 375-376, 384, 386 |
| src/rememberstack/adapters/converters/spreadsheet.py                                           |      239 |       14 |       58 |        5 |     93.6% |102, 183, 285, 372-373, 505, 511-512, 514, 520-522, 542, 545 |
| src/rememberstack/adapters/converters/table.py                                                 |      105 |        4 |       20 |        3 |     94.4% |66, 141, 197, 227 |
| src/rememberstack/adapters/converters/text.py                                                  |      101 |        2 |       14 |        0 |     98.3% |   194-195 |
| src/rememberstack/adapters/converters/time\_limit.py                                           |       22 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/adapters/converters/zip\_budget.py                                           |       17 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/adapters/fsit\_storage\_capture.py                                           |      286 |       37 |       78 |       28 |     81.0% |37, 44, 84, 89, 293, 339, 358, 365, 368, 379, 386, 394, 400, 406-410, 415-418, 427, 438, 446, 454, 460, 470, 484, 513, 547, 557, 563, 571, 579, 583, 587 |
| src/rememberstack/adapters/fsit\_storage\_capture\_transport.py                                |      273 |       48 |       46 |       16 |     79.9% |134, 146, 151-152, 158, 168, 198-199, 206, 209-210, 217, 239, 273-274, 277-281, 283, 323-324, 328, 334, 336-337, 344-346, 348-350, 360-361, 370, 385-386, 388, 391-392, 397-399, 410-411, 421-422, 424, 450 |
| src/rememberstack/adapters/generation\_recorder.py                                             |      134 |       17 |       14 |        4 |     85.8% |193-196, 211-231, 269-270, 288-\>290, 290-\>295, 299, 302-\>309 |
| src/rememberstack/adapters/managed/\_\_init\_\_.py                                             |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/managed/composite\_auth.py                                          |       22 |        2 |        4 |        0 |     92.3% |     53-54 |
| src/rememberstack/adapters/managed/perimeter\_trust.py                                         |      205 |       16 |       72 |       12 |     89.9% |122, 145, 169, 236, 241, 298-\>300, 343-344, 396, 428-429, 431, 438-439, 452, 476, 487, 495-\>exit |
| src/rememberstack/adapters/managed/signed\_token\_auth.py                                      |      136 |        1 |       62 |        1 |     99.0% |       171 |
| src/rememberstack/adapters/openai\_decisions.py                                                |      220 |       20 |       90 |       22 |     86.5% |91, 106, 110, 222, 231, 233, 250-\>266, 256, 286, 299, 304, 311-\>317, 349, 352, 362, 366, 371, 376, 391, 395, 425, 430 |
| src/rememberstack/adapters/openrouter.py                                                       |     1039 |       60 |      444 |       35 |     93.5% |101-102, 282, 714-715, 725, 744-749, 846-860, 921, 935, 956-959, 960-\>969, 965-\>969, 968, 1259, 1276, 1286, 1287-\>1289, 1319, 1340-1341, 1401-\>1391, 1439, 1456, 1460, 1462-\>1466, 1464, 1498-1499, 1517, 1531-1532, 1533-\>1536, 1712-1713, 1715, 1737-1738, 1807, 1812, 1833, 1994-1995, 2016-2017, 2019, 2023-\>2025, 2026-\>2035, 2039, 2064-2065, 2067, 2086, 2244-2245, 2249, 2292, 2316 |
| src/rememberstack/adapters/p1\_ranked.py                                                       |      195 |        8 |       56 |        5 |     94.8% |288, 347-349, 359-\>419, 381-382, 384, 473 |
| src/rememberstack/adapters/postgres\_p1.py                                                     |      761 |       67 |      228 |       39 |     87.9% |250, 298, 311, 341, 368, 399, 435, 471, 563, 630, 765-\>767, 928-931, 1006, 1044, 1084, 1086, 1169, 1182, 1205, 1212, 1317, 1344, 1679, 1703, 1792-1795, 1923, 1928, 1932-1936, 2052, 2164-2180, 2200, 2222, 2258-2273, 2302, 2321, 2370, 2502, 2517, 2564, 2612, 2618-2619, 2638 |
| src/rememberstack/adapters/provider\_identity.py                                               |       55 |        0 |       14 |        0 |    100.0% |           |
| src/rememberstack/adapters/routed.py                                                           |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/\_\_init\_\_.py                                            |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/control\_plane\_spend\_lease.py                            |      102 |       16 |       42 |        8 |     83.3% |66-67, 132, 155-164, 173, 175, 178-179, 181, 189-190, 195 |
| src/rememberstack/adapters/selfhost/git.py                                                     |      335 |       14 |       94 |       11 |     94.2% |103, 144, 149-\>162, 226-\>234, 339-\>341, 358, 370-\>374, 565, 663-665, 680-682, 698, 774-\>769, 787-788, 849 |
| src/rememberstack/adapters/selfhost/hashed\_bearer\_auth.py                                    |       47 |        8 |       12 |        4 |     79.7% |27, 46, 64-65, 70, 73-74, 76 |
| src/rememberstack/adapters/selfhost/managed\_metering.py                                       |       85 |       11 |       20 |        4 |     85.7% |52-53, 70, 120, 153-154, 165-166, 167-\>174, 183-184, 186 |
| src/rememberstack/adapters/selfhost/minio.py                                                   |      533 |       37 |      194 |       31 |     89.3% |249, 251, 268-\>exit, 300, 354, 358, 373-\>381, 434, 455-\>454, 459-460, 519-\>511, 586, 597, 598-\>595, 611, 615, 643-647, 651-655, 669, 673-\>672, 675, 685-\>673, 690-691, 701-702, 705, 736-\>exit, 754-761, 766, 803, 807, 816-817, 838-\>exit, 1146, 1173, 1212 |
| src/rememberstack/adapters/selfhost/mounts.py                                                  |       28 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/object\_store.py                                           |      185 |        6 |       72 |        8 |     94.6% |123-\>exit, 205-\>207, 247, 249, 256, 258, 264, 267 |
| src/rememberstack/adapters/selfhost/projection.py                                              |       19 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/queue.py                                                   |      121 |        8 |       30 |        3 |     92.7% |117, 187, 208-212, 222 |
| src/rememberstack/adapters/selfhost/telemetry.py                                               |       43 |        1 |        6 |        1 |     95.9% |        58 |
| src/rememberstack/adapters/selfhost/watcher.py                                                 |       31 |        1 |       10 |        1 |     95.1% |        39 |
| src/rememberstack/adapters/sentry.py                                                           |       87 |        9 |       32 |        7 |     86.6% |127-\>exit, 172-178, 205-\>213, 207-\>213, 210, 219, 222, 225 |
| src/rememberstack/adapters/systemone.py                                                        |       62 |        4 |       20 |        1 |     93.9% |49, 143-145 |
| src/rememberstack/adapters/testing/\_\_init\_\_.py                                             |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/cost\_meter.py                                              |        4 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/model\_provider.py                                          |       35 |        1 |        4 |        1 |     94.9% |        50 |
| src/rememberstack/adapters/testing/profile\_refresher.py                                       |       15 |        2 |        0 |        0 |     86.7% |     25-26 |
| src/rememberstack/adapters/testing/queue.py                                                    |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/systemone.py                                                |       56 |        1 |        6 |        1 |     96.8% |        97 |
| src/rememberstack/adapters/testing/telemetry.py                                                |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/typesafe.py                                                         |      212 |        6 |       72 |        4 |     96.5% |123-124, 380, 386, 416, 482 |
| src/rememberstack/adapters/vertex.py                                                           |      323 |       46 |       98 |       16 |     83.8% |210-245, 518-\>487, 565-573, 580-581, 583, 591-592, 600-603, 670, 684, 693, 695, 702, 709, 712, 714, 752, 761-\>749, 763-\>765, 767-769, 797, 819 |
| src/rememberstack/client.py                                                                    |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/\_\_init\_\_.py                                                         |      103 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/assured\_operation\_linter.py                                           |       33 |        4 |       18 |        4 |     84.3% |58, 81, 88, 93 |
| src/rememberstack/core/blockizer.py                                                            |      116 |        6 |       42 |        6 |     92.4% |114, 258, 273, 302, 308, 310 |
| src/rememberstack/core/chunker.py                                                              |       76 |        0 |       22 |        0 |    100.0% |           |
| src/rememberstack/core/concise\_adjudication.py                                                |      303 |        9 |      142 |       17 |     94.2% |74, 83-\>81, 87-\>85, 91-\>89, 132, 145, 212-\>222, 302-\>305, 342-\>347, 356, 416, 422, 425-\>430, 461-\>463, 511, 568, 606 |
| src/rememberstack/core/consumption\_skill.py                                                   |       77 |        0 |       10 |        1 |     98.9% | 304-\>306 |
| src/rememberstack/core/content\_detection.py                                                   |      415 |       27 |      186 |       21 |     91.0% |112, 187, 221, 232-235, 244, 348, 369, 375-377, 386-\>402, 402-\>428, 419-\>428, 466, 469, 478, 493, 517, 522, 524, 674-\>681, 677-680, 689, 771, 808 |
| src/rememberstack/core/context\_references.py                                                  |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/conversion.py                                                           |      100 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/core\_manifest.py                                                       |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/corpus\_export.py                                                       |      261 |        7 |       90 |        7 |     96.0% |122, 384, 470, 526, 530, 665, 788 |
| src/rememberstack/core/corpus\_reader.py                                                       |      127 |        7 |       58 |        7 |     92.4% |107, 108-\>101, 118, 125, 129-130, 157, 213 |
| src/rememberstack/core/cursor\_scope.py                                                        |       18 |        5 |        6 |        0 |     62.5% |     40-44 |
| src/rememberstack/core/document\_filters.py                                                    |      112 |        2 |       32 |        0 |     98.6% |   145-146 |
| src/rememberstack/core/document\_metadata.py                                                   |       19 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/core/embedding\_input\_policy.py                                             |      191 |       13 |       74 |        9 |     89.4% |140-\>149, 159, 215-216, 258, 284-290, 310-\>312, 332, 333-\>335, 341 |
| src/rememberstack/core/entity\_profile\_input.py                                               |        5 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/extension\_packs.py                                                     |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/extraction\_eligibility.py                                              |       22 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/fact\_application.py                                                    |       44 |        6 |       28 |        6 |     83.3% |52, 62, 64, 76, 78, 82 |
| src/rememberstack/core/fact\_label.py                                                          |        6 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/fact\_windows.py                                                        |       71 |        4 |       38 |        4 |     92.7% |55, 57, 69, 146 |
| src/rememberstack/core/file\_card.py                                                           |      150 |        3 |       36 |        2 |     97.3% |118, 254, 269 |
| src/rememberstack/core/forget.py                                                               |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/format\_registry.py                                                     |       94 |        0 |       28 |        0 |    100.0% |           |
| src/rememberstack/core/hosted\_embedding\_ceiling.py                                           |       39 |        1 |        8 |        1 |     95.7% |        34 |
| src/rememberstack/core/knowledge\_authored.py                                                  |      170 |       23 |       72 |       12 |     85.5% |116-117, 141, 160, 167, 172-173, 185, 193-196, 216-217, 223, 233-234, 239, 245-246, 250, 252, 255, 261-\>263 |
| src/rememberstack/core/knowledge\_compile.py                                                   |      101 |        9 |       48 |        5 |     87.9% |39, 126, 165-167, 179-181, 197 |
| src/rememberstack/core/knowledge\_fact\_sheet.py                                               |       77 |        5 |       30 |        5 |     90.7% |40, 82, 101, 149, 218 |
| src/rememberstack/core/knowledge\_hashing.py                                                   |       17 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/knowledge\_planner.py                                                   |       33 |        4 |       14 |        4 |     83.0% |33, 35, 48, 50 |
| src/rememberstack/core/knowledge\_writer.py                                                    |       71 |        1 |       30 |        1 |     98.0% |        24 |
| src/rememberstack/core/managed\_tokens.py                                                      |       34 |        2 |        6 |        2 |     90.0% |    44, 48 |
| src/rememberstack/core/metering.py                                                             |       61 |        0 |       10 |        1 |     98.6% | 153-\>158 |
| src/rememberstack/core/object\_keys.py                                                         |       10 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/object\_transfer.py                                                     |       23 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/core/open\_query\_prose.py                                                   |       20 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/oversized\_chunks.py                                                    |      130 |        4 |       50 |        5 |     95.0% |194, 209-\>exit, 221, 223, 262 |
| src/rememberstack/core/ranking.py                                                              |       66 |        8 |       20 |        6 |     83.7% |60, 125, 127, 166, 178-179, 186, 197 |
| src/rememberstack/core/section\_snap.py                                                        |       63 |        3 |       26 |        3 |     93.3% |122, 177, 203 |
| src/rememberstack/core/selection\_references.py                                                |      149 |       11 |       50 |       11 |     88.9% |117, 126, 138, 233, 235, 246, 267, 358, 361, 365, 368 |
| src/rememberstack/core/source\_origins.py                                                      |       45 |        0 |       10 |        0 |    100.0% |           |
| src/rememberstack/core/source\_passages.py                                                     |      175 |       17 |       68 |       12 |     87.2% |56, 151, 166, 191, 218, 275, 300, 305, 315, 320, 354, 357-358, 365-367, 410 |
| src/rememberstack/core/source\_provenance.py                                                   |       70 |        1 |       40 |        2 |     97.3% |54, 101-\>exit |
| src/rememberstack/core/storage\_capture.py                                                     |      127 |       14 |       62 |       14 |     85.2% |107, 163, 165, 168, 173, 175, 189, 191, 194, 196, 198, 200, 212, 258 |
| src/rememberstack/core/storage\_routing.py                                                     |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/structure\_skeleton.py                                                  |      368 |        9 |      144 |       12 |     95.9% |170, 216-\>218, 242, 245, 518, 520, 565-\>567, 644, 797-\>796, 865, 867, 930 |
| src/rememberstack/core/temporal.py                                                             |       78 |        5 |       38 |        5 |     91.4% |55, 88, 120, 143, 156 |
| src/rememberstack/core/text\_origin.py                                                         |       24 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/text\_scope.py                                                          |       67 |        1 |       12 |        1 |     97.5% |       118 |
| src/rememberstack/eval/\_\_init\_\_.py                                                         |       17 |        2 |        2 |        1 |     84.2% |  120, 129 |
| src/rememberstack/eval/consumption.py                                                          |       43 |        2 |        8 |        2 |     92.2% |    84, 87 |
| src/rememberstack/eval/harness.py                                                              |       40 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/eval/lifecycle.py                                                            |       57 |        2 |        8 |        2 |     93.8% |   64, 159 |
| src/rememberstack/eval/operational\_scale.py                                                   |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/eval/resolution.py                                                           |       90 |        1 |       20 |        1 |     98.2% |       273 |
| src/rememberstack/eval/retrieval\_spikes.py                                                    |       16 |       16 |        0 |        0 |      0.0% |      3-39 |
| src/rememberstack/eval/skeleton.py                                                             |       73 |        7 |       26 |        7 |     85.9% |104, 113, 132, 155, 186, 189, 218 |
| src/rememberstack/llm/\_\_init\_\_.py                                                          |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/\_\_init\_\_.py                                                        |      400 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/adjudication.py                                                        |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/assured\_operations.py                                                 |       67 |        1 |        2 |        1 |     97.1% |       130 |
| src/rememberstack/model/auth.py                                                                |       42 |        0 |        8 |        0 |    100.0% |           |
| src/rememberstack/model/blocks.py                                                              |       28 |        2 |        4 |        2 |     87.5% |    41, 47 |
| src/rememberstack/model/chunks.py                                                              |      114 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/claims.py                                                              |      142 |        1 |       12 |        1 |     98.7% |       179 |
| src/rememberstack/model/client.py                                                              |       61 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/component\_version.py                                                  |       64 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/model/concise\_adjudication.py                                               |       61 |        6 |       16 |        6 |     84.4% |52, 114, 126, 131, 139, 141 |
| src/rememberstack/model/consumption.py                                                         |       29 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/content\_detection.py                                                  |        4 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/conversion.py                                                          |      179 |       10 |       26 |        4 |     91.2% |116, 211, 249, 320, 348-350, 368-370 |
| src/rememberstack/model/deployment.py                                                          |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/document\_metadata.py                                                  |       26 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/documents.py                                                           |      215 |        3 |        6 |        2 |     97.7% |157, 159, 437 |
| src/rememberstack/model/envelope.py                                                            |      240 |        2 |       10 |        2 |     98.4% |  109, 733 |
| src/rememberstack/model/evaluation.py                                                          |       27 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/fact\_application.py                                                   |       61 |        6 |       16 |        6 |     84.4% |32, 97, 109, 116, 124, 126 |
| src/rememberstack/model/fact\_windows.py                                                       |       60 |        4 |       28 |        4 |     90.9% |80, 85, 90, 119 |
| src/rememberstack/model/forget.py                                                              |       31 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/git.py                                                                 |        6 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/identity.py                                                            |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/knowledge.py                                                           |      369 |       23 |       38 |       13 |     89.2% |216, 255, 336, 348, 367, 379, 408, 565, 582, 610-621, 633-635, 664, 679, 700, 746 |
| src/rememberstack/model/knowledge\_authored.py                                                 |      135 |        2 |        8 |        1 |     97.9% |   29, 190 |
| src/rememberstack/model/knowledge\_planner.py                                                  |      212 |       15 |       32 |       11 |     88.5% |47, 106, 139, 145, 160, 189, 194, 196, 238, 275-277, 291, 312, 376 |
| src/rememberstack/model/lifecycle.py                                                           |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/metering.py                                                            |      299 |       15 |       56 |       15 |     91.5% |117, 143, 145, 175, 222, 232, 268, 272, 286, 307, 350, 355, 470, 480, 486 |
| src/rememberstack/model/model\_provider.py                                                     |       56 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/mounts.py                                                              |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/object\_store.py                                                       |       41 |        0 |       14 |        2 |     96.4% |80-\>82, 82-\>84 |
| src/rememberstack/model/occurrence\_provenance.py                                              |      181 |       11 |       50 |        8 |     91.8% |150-151, 165, 168-\>174, 197, 280, 299-300, 370, 415, 433, 451 |
| src/rememberstack/model/operational\_scale.py                                                  |       25 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/operations.py                                                          |       64 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/processing.py                                                          |      100 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/processing\_layers.py                                                  |      105 |        0 |       38 |        0 |    100.0% |           |
| src/rememberstack/model/provider\_cost.py                                                      |       52 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/queue.py                                                               |       51 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/relations.py                                                           |       44 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/model/resolution.py                                                          |       46 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/retrieval\_spikes.py                                                   |       26 |        7 |        2 |        0 |     67.9% | 49-56, 61 |
| src/rememberstack/model/route\_custody.py                                                      |      195 |        8 |       46 |        3 |     95.4% |259-\>261, 262-263, 336, 345, 393, 424-425, 432 |
| src/rememberstack/model/sections.py                                                            |      188 |        3 |       10 |        3 |     97.0% |291, 295, 301 |
| src/rememberstack/model/spend\_lease.py                                                        |      125 |        1 |       36 |        1 |     98.8% |       146 |
| src/rememberstack/model/storage\_capture.py                                                    |      132 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/model/telemetry.py                                                           |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/\_\_init\_\_.py                                                        |       18 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/auth.py                                                                |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/connector.py                                                           |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/cost\_meter.py                                                         |        6 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/git.py                                                                 |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/metering.py                                                            |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/model\_provider.py                                                     |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/mounts.py                                                              |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/object\_store.py                                                       |       24 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/p1\_index.py                                                           |      118 |        1 |       18 |        1 |     98.5% |       314 |
| src/rememberstack/ports/postgres\_read.py                                                      |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/profile\_refresher.py                                                  |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/purge.py                                                               |       24 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/queue.py                                                               |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/storage\_capture.py                                                    |       18 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/systemone.py                                                           |       24 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/ports/telemetry.py                                                           |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/profiles/\_\_init\_\_.py                                                     |        7 |        1 |        2 |        1 |     77.8% |        20 |
| src/rememberstack/profiles/managed\_storage\_capture.py                                        |      465 |      114 |      182 |       27 |     71.1% |150-167, 199, 287-358, 362-374, 382-396, 423, 436, 466, 484, 495-559, 584, 613, 632-\>634, 639, 644, 683, 689-690, 701, 708-731, 759-760, 771-783, 792, 796-\>813, 851, 879, 887, 889, 1048, 1050, 1053, 1055, 1070, 1073, 1106, 1119, 1163 |
| src/rememberstack/profiles/selfhost.py                                                         |     1065 |      139 |      224 |       23 |     85.9% |333, 368, 378, 392, 402, 406, 410, 465, 490, 633-634, 753, 782, 792, 800, 808-824, 946-970, 1037, 1325-1346, 1395-1489, 1508, 1539, 1807-1819, 1840-1855, 1908, 1982-1984, 2003-2012, 2066, 2334, 2352-2356, 2384-2421, 2429, 2433, 2448, 2456, 2555, 2589, 2833 |
| src/rememberstack/profiles/selfhost\_forget.py                                                 |       68 |       10 |        4 |        1 |     81.9% |130-133, 137, 143, 148, 170-179, 183 |
| src/rememberstack/profiles/selfhost\_operations.py                                             |       70 |        5 |        4 |        0 |     93.2% |79-82, 145-146 |
| src/rememberstack/profiles/storage\_capture\_batch.py                                          |      140 |       28 |       32 |        2 |     79.1% |72-101, 120-121, 199, 228, 238 |
| src/rememberstack/profiles/storage\_capture\_profile.py                                        |      121 |        5 |       20 |        5 |     92.9% |279, 291, 374, 379, 437 |
| src/rememberstack/spine/\_\_init\_\_.py                                                        |       52 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/apply\_fact\_decision.py                                               |      143 |       12 |       38 |        3 |     89.5% |53, 78, 230-255 |
| src/rememberstack/spine/assured\_operations.py                                                 |       87 |        3 |        8 |        1 |     95.8% | 39-40, 82 |
| src/rememberstack/spine/backfill.py                                                            |       32 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/catalog\_contract.py                                                   |      161 |       25 |       74 |       25 |     78.7% |577, 602, 615, 669, 688, 716, 729, 770, 783, 798, 820, 844, 861, 872, 882, 892, 948, 988, 990, 992, 994, 996, 998, 1000, 1052 |
| src/rememberstack/spine/chunk\_catalog.py                                                      |      171 |        7 |       46 |        8 |     93.1% |59, 117-\>exit, 189-\>197, 194-196, 225, 338, 361, 408-\>389, 447 |
| src/rememberstack/spine/chunk\_reuse.py                                                        |       23 |        1 |        4 |        1 |     92.6% |        46 |
| src/rememberstack/spine/claim\_catalog.py                                                      |      150 |       12 |       48 |       10 |     87.9% |68, 159, 175, 195, 214, 248, 256, 314, 329-331, 620 |
| src/rememberstack/spine/component\_versions.py                                                 |       49 |        2 |       10 |        2 |     93.2% |   94, 166 |
| src/rememberstack/spine/consumption.py                                                         |       20 |        1 |        2 |        1 |     90.9% |        32 |
| src/rememberstack/spine/corpus\_export.py                                                      |       30 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/corpus\_publication.py                                                 |      140 |       19 |       32 |        9 |     81.4% |87, 125, 131-134, 152-153, 157, 240-\>exit, 249-252, 270-280, 312, 346-347, 365, 385-\>367 |
| src/rememberstack/spine/cost\_export.py                                                        |      212 |       15 |       40 |        8 |     90.9% |96, 197, 284, 303-304, 337, 345-346, 360, 378, 388-389, 391, 398, 433 |
| src/rememberstack/spine/deployment\_bootstrap.py                                               |       73 |        0 |       16 |        0 |    100.0% |           |
| src/rememberstack/spine/discards.py                                                            |       57 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/document\_bindings.py                                                  |      188 |        9 |       54 |        8 |     93.0% |133, 148, 156, 162, 166, 171-172, 254, 295-\>275, 320 |
| src/rememberstack/spine/document\_catalog.py                                                   |      436 |       18 |      134 |       16 |     93.3% |123, 130-132, 304-\>313, 906, 1000, 1029, 1240, 1251-\>1288, 1346-1354, 1871-\>1882, 1873, 1878, 1880, 1937-1943, 1956, 1980 |
| src/rememberstack/spine/document\_inventory.py                                                 |       57 |        1 |        8 |        1 |     96.9% |       270 |
| src/rememberstack/spine/document\_metadata.py                                                  |       73 |        3 |       18 |        3 |     93.4% |107, 141, 239 |
| src/rememberstack/spine/document\_references.py                                                |      488 |       24 |      166 |       25 |     92.2% |112, 200, 212, 222, 399, 403-\>397, 451, 453, 455, 471-\>473, 485, 495, 567, 594, 672, 688, 751-\>759, 870, 898-903, 943, 1067, 1119, 1120-\>1124, 1123, 1128 |
| src/rememberstack/spine/document\_search.py                                                    |      327 |        3 |       92 |        4 |     98.3% |563, 567-\>558, 788, 1231 |
| src/rememberstack/spine/effective\_time.py                                                     |      131 |        1 |       38 |        1 |     98.8% |        94 |
| src/rememberstack/spine/entity\_eligibility.py                                                 |       29 |        3 |       12 |        3 |     85.4% |48, 60, 89 |
| src/rememberstack/spine/entity\_registry.py                                                    |       49 |        6 |        4 |        1 |     83.0% |62-\>80, 115, 119-125 |
| src/rememberstack/spine/extension\_packs.py                                                    |       39 |        1 |       16 |        1 |     96.4% |       100 |
| src/rememberstack/spine/fact\_adjudication.py                                                  |      290 |       19 |       98 |       17 |     90.7% |172, 215, 217, 300, 343-\>348, 354-\>408, 366-\>370, 380, 384-\>408, 422-424, 449, 481-484, 569, 580, 592, 597, 599, 657, 703, 718, 798-\>817 |
| src/rememberstack/spine/fact\_application\_inputs.py                                           |      129 |        7 |       40 |        8 |     91.1% |67, 94, 180, 255, 284, 425, 507, 509-\>508 |
| src/rememberstack/spine/fact\_applications.py                                                  |      143 |        6 |       40 |        6 |     93.4% |153, 178, 274, 282, 336, 671 |
| src/rememberstack/spine/fact\_catalog.py                                                       |      165 |       28 |       24 |        4 |     81.0% |50, 64, 89-90, 103-\>exit, 155, 327-\>329, 349, 360-365, 371-372, 381-382, 405-416, 422-431, 453-463 |
| src/rememberstack/spine/fact\_graph\_contract.py                                               |       56 |        2 |       20 |        1 |     96.1% |     94-98 |
| src/rememberstack/spine/fact\_window\_review.py                                                |      169 |        8 |       38 |        7 |     92.8% |186, 193, 242, 244, 346-355, 433, 497 |
| src/rememberstack/spine/file\_promotion.py                                                     |      289 |       71 |      116 |       26 |     69.6% |145, 187, 266, 303-304, 313-329, 343-344, 378-\>385, 409-414, 417-422, 427-432, 434-441, 483-490, 496-501, 508-515, 535-\>542, 571-\>618, 577-584, 591-599, 608-616, 624-631, 634-640, 659-681, 713, 716-721, 726, 729-735, 746-752, 756-771 |
| src/rememberstack/spine/forget.py                                                              |      377 |       10 |       52 |        5 |     96.0% |138, 206-209, 389-390, 507-508, 595-\>exit, 1039 |
| src/rememberstack/spine/graph\_catalog.py                                                      |      122 |       12 |       44 |       10 |     86.7% |126-129, 141, 180, 184-\>186, 188, 315-316, 319, 336-337, 349, 428 |
| src/rememberstack/spine/identity\_convergence.py                                               |     1165 |       20 |      380 |       16 |     97.7% |301, 1329, 1521, 1920-\>1913, 1985-\>1987, 2039-2046, 2072-2074, 2172, 2188, 2392, 2405-2406, 2556, 2713, 2944, 3091, 3138, 3291, 3302-\>3299 |
| src/rememberstack/spine/identity\_decisions.py                                                 |       85 |        2 |       20 |        2 |     96.2% |   81, 190 |
| src/rememberstack/spine/identity\_merges.py                                                    |      141 |        6 |       30 |        6 |     93.0% |72, 75, 91, 241, 275, 372 |
| src/rememberstack/spine/identity\_surface.py                                                   |       91 |        2 |       14 |        2 |     96.2% |  218, 225 |
| src/rememberstack/spine/knowledge.py                                                           |     1300 |      113 |      470 |       98 |     87.5% |155, 170, 234, 244, 269, 275-\>exit, 288, 299, 311, 315, 365, 404, 438, 495-500, 529, 596-605, 619, 634, 662-\>658, 712, 725, 886, 914, 1000, 1021, 1049, 1137, 1185, 1220, 1229, 1273, 1289, 1316, 1359, 1383, 1387, 1389, 1441, 1443, 1445, 1447, 1464, 1471, 1475, 1505, 1512, 1514-\>1528, 1566, 1672, 1689, 1706, 1725-1729, 1825-1828, 1927, 1947, 1969, 2005, 2012, 2014-2015, 2022, 2035, 2060-2073, 2113, 2141, 2154, 2163, 2185, 2187, 2191, 2199, 2222, 2245, 2351, 2360, 2364, 2381, 2384, 2454, 2481, 2497, 2519, 2542, 2548-\>2555, 2555-\>2562, 2583, 2594, 2652-\>2657, 2681-2684, 2777, 2781-\>2794, 2794-\>2802, 2802-\>2808, 2844, 2865-2870, 2905-\>2912, 2912-\>2922, 3005-3008, 3053-3062, 3088, 3188, 3205 |
| src/rememberstack/spine/layer\_upgrade.py                                                      |      249 |       30 |       86 |       19 |     84.2% |158, 188, 195, 200, 207, 227, 230-231, 244, 301, 307-317, 401, 512-514, 530, 536-537, 551-552, 554-555, 557-558, 571-572, 575-576 |
| src/rememberstack/spine/lifecycle.py                                                           |      375 |        4 |       42 |        4 |     98.1% |171, 527, 564, 858 |
| src/rememberstack/spine/live\_carriage.py                                                      |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/managed\_metering.py                                                   |      526 |       47 |      196 |       36 |     88.2% |85, 254, 409, 411, 427, 432, 434, 436, 438, 440, 442, 480, 549, 552-\>565, 615, 659, 663, 720-723, 725-728, 746, 816, 819, 821, 823, 825, 828-832, 841, 844, 848, 852, 857, 867, 987-\>929, 1009-1010, 1018-1019, 1143, 1161-\>1171, 1188-1190 |
| src/rememberstack/spine/migrations/\_\_init\_\_.py                                             |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/\_helpers.py                                                |      154 |        8 |       88 |        4 |     94.2% |172-177, 198-200, 207-\>211, 213-\>215 |
| src/rememberstack/spine/migrations/env.py                                                      |       71 |        2 |       14 |        3 |     94.1% |42, 62, 69-\>exit |
| src/rememberstack/spine/migrations/versions/\_\_init\_\_.py                                    |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0001\_extensions\_enums.py                 |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0002\_infrastructure\_registries.py        |       18 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0003\_entities\_evaluation\_e0\_e1.py      |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0004\_claims\_facts\_evidence.py           |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0005\_projection\_knowledge\_retrieval.py  |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p0\_02\_0006\_partitions\_views.py                 |       18 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p1\_03\_0018\_claimify\_loss\_ledger.py            |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p1\_04\_0019\_d79\_structure\_generations.py       |       26 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p2\_06\_0007\_invalidated\_outcome.py              |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p3\_01\_0008\_document\_version\_target.py         |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p3\_05\_0009\_reconcile\_stage.py                  |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p3\_07\_0010\_lifecycle\_eval\_suite.py            |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p4\_01\_0011\_survivor\_view\_rewrite.py           |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p5\_07\_0020\_retrieval\_batch\_b\_indexes.py      |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p6\_02\_0012\_knowledge\_compile\_recovery.py      |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p6\_04\_0013\_knowledge\_writer\_ledger.py         |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p6\_05\_0014\_knowledge\_planner\_runtime.py       |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p6\_06\_0015\_authored\_dispatch\_runtime.py       |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p7\_02\_0016\_operational\_eval\_suite.py          |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p7\_05\_0017\_hard\_forget.py                      |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p8\_01\_0021\_d80\_embedding\_input.py             |       16 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p8\_01\_0022\_d80\_packaging\_fields.py            |       12 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_01\_0022\_memory\_v1\_query\_space.py          |       31 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_02\_0023\_query\_space\_roles.py               |       57 |        0 |       12 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_03\_0024\_facts\_as\_of.py                     |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_04\_0025\_coordinate\_binding.py               |       63 |        2 |       26 |        2 |     95.5% |  889, 907 |
| src/rememberstack/spine/migrations/versions/p9\_05\_0026\_graph\_helpers.py                    |       56 |        1 |       14 |        1 |     97.1% |       670 |
| src/rememberstack/spine/migrations/versions/p9\_06\_0027\_saved\_query\_registry.py            |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_07\_0028\_chunk\_extract\_indexes.py           |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_08\_0029\_normalize\_claim\_fanout.py          |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_09\_0030\_fact\_authority\_performance.py      |       47 |        1 |       16 |        1 |     96.8% |       267 |
| src/rememberstack/spine/migrations/versions/p9\_10\_0031\_entity\_obs\_flush\_fanout.py        |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_11\_0032\_surface\_cost\_ledger.py             |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_13\_0034\_postgres\_p1\_search.py              |       20 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_14\_0035\_drop\_entity\_type.py                |       37 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_15\_0036\_global\_resolution\_eval.py          |       24 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_16\_0037\_entity\_profile\_projection.py       |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_17\_0038\_postgres19\_live\_graph.py           |       68 |        0 |        8 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_18\_0039\_graph\_entity\_provenance\_plan.py   |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_19\_0040\_graph\_tenant\_planner\_settings.py  |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_20\_0041\_resolution\_uncertainty.py           |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_21\_0042\_ingest\_principal.py                 |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_22\_0043\_document\_entity\_bindings.py        |       20 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_23\_0044\_drop\_generic\_identifier\_guard.py  |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_24\_0045\_managed\_text\_metering.py           |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_25\_0046\_document\_inventory\_order.py        |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_26\_0047\_canonical\_bounds.py                 |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_27\_0048\_query\_space\_canonical\_bounds.py   |       41 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_28\_0049\_context\_operation\_names.py         |       27 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_29\_0050\_no\_route\_defer\_reason.py          |       17 |        4 |        0 |        0 |     76.5% |     88-97 |
| src/rememberstack/spine/migrations/versions/p9\_30\_0051\_mutable\_fact\_windows.py            |       40 |        3 |       10 |        2 |     90.0% |367, 377, 430 |
| src/rememberstack/spine/migrations/versions/p9\_31\_0052\_multi\_span\_claim\_evidence.py      |       28 |        1 |        4 |        1 |     93.8% |        77 |
| src/rememberstack/spine/migrations/versions/p9\_32\_0053\_source\_reference\_context.py        |       18 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_33\_0054\_perimeter\_state.py                  |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_34\_0055\_embedding\_model\_indexes.py         |       14 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_35\_0056\_document\_metadata.py                |       24 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_36\_0057\_own\_document\_name\_span.py         |       16 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_37\_0058\_extraction\_eligibility.py           |       25 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_38\_0059\_d140\_effective\_time.py             |      190 |        4 |       52 |        4 |     96.7% |1180, 1210, 1360, 1749 |
| src/rememberstack/spine/migrations/versions/p9\_39\_0060\_d140\_period\_window\_review.py      |       13 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_40\_0061\_citation\_path\_projection.py        |       30 |        1 |        0 |        0 |     96.7% |       100 |
| src/rememberstack/spine/migrations/versions/p9\_41\_0062\_processing\_layers.py                |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_42\_0063\_entity\_counts\_demand.py            |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_43\_0064\_claim\_leases.py                     |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_44\_0065\_drop\_property\_graphs.py            |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_45\_0066\_fact\_counts\_demand.py              |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_46\_0067\_generic\_meter.py                    |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_47\_0068\_mention\_chunk\_lookup.py            |      114 |       14 |       56 |       15 |     82.9% |119, 125, 149, 156, 165, 208, 210, 234, 260, 262, 284, 287, 288-\>279, 294, 300 |
| src/rememberstack/spine/migrations/versions/p9\_48\_0069\_shared\_eligibility.py               |       43 |        0 |        8 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_49\_0070\_corpus\_publication\_marker.py       |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_50\_0071\_corpus\_publication\_work.py         |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_51\_0072\_corpus\_paths.py                     |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_52\_0073\_corpus\_reconcile.py                 |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_53\_0074\_document\_tags.py                    |       33 |        1 |       10 |        1 |     95.3% |       136 |
| src/rememberstack/spine/migrations/versions/p9\_54\_0075\_forget\_records.py                   |       64 |        4 |       14 |        2 |     89.7% |107, 157-159 |
| src/rememberstack/spine/migrations/versions/p9\_55\_0076\_archive.py                           |      123 |       21 |       26 |        9 |     78.5% |175, 205, 232, 322, 344, 496-497, 541-560, 600, 609, 628 |
| src/rememberstack/spine/migrations/versions/p9\_56\_0077\_keyed\_memory\_survivor.py           |       16 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_57\_0078\_graph\_survivor\_projection.py       |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_58\_0079\_claim\_history\_by\_id.py            |       18 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_59\_0080\_chunk\_span\_kind.py                 |       16 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_60\_0081\_split\_version\_index.py             |       61 |        7 |       26 |        9 |     81.6% |62, 84, 88-\>93, 95, 104, 106, 127, 128-\>118, 134 |
| src/rememberstack/spine/migrations/versions/p9\_61\_0082\_profile\_salience\_indexes\_v2.py    |       67 |        5 |       28 |        5 |     89.5% |103, 161, 164, 186, 191 |
| src/rememberstack/spine/migrations/versions/p9\_62\_0083\_meter\_v4.py                         |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_63\_0084\_identity\_convergence.py             |       25 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_64\_0085\_document\_bindings\_entity\_index.py |       62 |        5 |       26 |        5 |     88.6% |73, 105, 117, 138, 147 |
| src/rememberstack/spine/migrations/versions/p9\_65\_0086\_key\_mention\_survivor.py            |       17 |        1 |        2 |        1 |     89.5% |        29 |
| src/rememberstack/spine/migrations/versions/p9\_66\_0087\_provider\_cost.py                    |       20 |        2 |        6 |        3 |     80.8% |34, 36, 39-\>43 |
| src/rememberstack/spine/migrations/versions/p9\_67\_0088\_pending\_processing\_quote.py        |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_68\_0089\_discard\_object.py                   |       42 |        3 |       16 |        3 |     89.7% |77, 102, 109 |
| src/rememberstack/spine/migrations/versions/p9\_69\_0090\_identity\_verdict\_outcomes.py       |       24 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_70\_0091\_identity\_outage\_backoffs.py        |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_71\_0092\_identity\_review\_comments.py        |       13 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_72\_0093\_identity\_outcome\_indexes.py        |       57 |        5 |       20 |        5 |     87.0% |79, 113, 123, 130, 133 |
| src/rememberstack/spine/migrations/versions/p9\_73\_0094\_merge\_events\_recent.py             |       52 |        5 |       16 |        5 |     85.3% |49, 83, 106, 113, 116 |
| src/rememberstack/spine/migrations/versions/p9\_74\_0095\_document\_t0\_v2.py                  |       84 |        6 |       28 |        7 |     88.4% |282, 302, 362, 384, 393, 394-\>378, 400 |
| src/rememberstack/spine/migrations/versions/p9\_75\_0096\_claim\_evidence\_lookup.py           |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_76\_0097\_review\_support\_probe.py            |       57 |        4 |       18 |        4 |     89.3% |58, 115, 122, 125 |
| src/rememberstack/spine/migrations/versions/p9\_77\_0098\_entity\_survivors.py                 |       33 |        2 |        8 |        2 |     90.2% |  306, 345 |
| src/rememberstack/spine/migrations/versions/p9\_78\_0099\_backfill\_entity\_survivors.py       |       28 |        2 |        8 |        2 |     88.9% |    41, 52 |
| src/rememberstack/spine/migrations/versions/p9\_79\_0100\_stored\_survivor\_reads.py           |       46 |        2 |       10 |        2 |     92.9% |   89, 188 |
| src/rememberstack/spine/migrations/versions/p9\_80\_0101\_drop\_deployment\_id.py              |      112 |        3 |       48 |        3 |     96.2% |4070, 4134, 4138 |
| src/rememberstack/spine/migrations/versions/p9\_81\_0102\_keyed\_evidence\_arms.py             |      117 |        7 |       38 |        7 |     91.0% |57, 70, 252, 291, 303, 325, 332 |
| src/rememberstack/spine/migrations/versions/p9\_82\_0103\_database\_jit\_off.py                |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_83\_0104\_carried\_occurrence\_join.py         |       29 |        2 |        6 |        2 |     88.6% |    46, 71 |
| src/rememberstack/spine/migrations/versions/p9\_84\_0105\_fact\_claim\_counts.py               |       45 |        3 |        8 |        3 |     88.7% |75, 91, 153 |
| src/rememberstack/spine/migrations/versions/p9\_85\_0106\_managed\_layer\_upgrades.py          |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/versions/p9\_86\_0107\_file\_processing\_levels.py          |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/new\_work.py                                                           |       36 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/operations.py                                                          |       85 |        1 |        4 |        1 |     97.8% |       187 |
| src/rememberstack/spine/pending\_processing\_quotes.py                                         |       13 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/perimeter\_state.py                                                    |       23 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/period\_adjudication.py                                                |      118 |        2 |       26 |        2 |     97.2% |  182, 610 |
| src/rememberstack/spine/postgres\_graph\_sql.py                                                |       20 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/processing\_layers.py                                                  |      395 |       19 |      144 |       11 |     93.7% |161-163, 345-346, 443-445, 574, 691, 692-\>713, 701, 703-710, 849, 966, 1021, 1138, 1151 |
| src/rememberstack/spine/profile\_refresher.py                                                  |      366 |       27 |      114 |       24 |     89.0% |144, 156-\>132, 158, 211, 222, 241, 244-\>250, 264, 308-315, 371, 416-423, 430-431, 452-456, 549, 562-\>564, 588, 659, 697, 742, 759, 777, 804, 850, 917, 954 |
| src/rememberstack/spine/provider\_cost.py                                                      |      399 |       26 |      138 |       22 |     90.7% |82, 85, 123-\>125, 181, 200, 256, 272, 302, 330, 351, 365-366, 436-438, 494, 499, 509, 511, 517, 527, 553, 561, 648, 726-\>exit, 859, 886, 896 |
| src/rememberstack/spine/query\_space/\_\_init\_\_.py                                           |       40 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/ast\_serializer.py                                        |       27 |        4 |       10 |        2 |     83.8% |77-78, 82, 102 |
| src/rememberstack/spine/query\_space/canonical.py                                              |       71 |        2 |       32 |        1 |     97.1% |   89, 137 |
| src/rememberstack/spine/query\_space/catalog.py                                                |       31 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/deletion\_matrix.py                                       |       80 |        2 |       18 |        1 |     96.9% |  579, 585 |
| src/rememberstack/spine/query\_space/manifest.py                                               |      192 |       18 |       48 |       13 |     87.1% |159, 652, 668, 714, 804, 810, 818, 888, 968, 985, 992-995, 1000, 1005, 1016, 1027, 1167, 1169 |
| src/rememberstack/spine/query\_space/quarantine.py                                             |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/source\_definitions.py                                    |      143 |        5 |       34 |        5 |     94.4% |244, 322, 327, 333, 355 |
| src/rememberstack/spine/query\_space/workload/\_\_init\_\_.py                                  |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/workload/loader.py                                        |      247 |        1 |      110 |        1 |     99.4% |       470 |
| src/rememberstack/spine/readiness.py                                                           |      279 |       25 |      104 |       12 |     88.3% |165, 421-\>427, 450-\>455, 737-745, 757, 800, 802-\>815, 808-\>802, 816, 840, 842, 850, 852, 856-861, 864-869 |
| src/rememberstack/spine/recognition\_question.py                                               |      118 |        2 |       42 |        2 |     97.5% |  229, 237 |
| src/rememberstack/spine/references.py                                                          |      233 |        6 |       44 |        4 |     96.4% |328-329, 338, 461, 486, 649 |
| src/rememberstack/spine/resolver.py                                                            |      423 |       10 |      104 |        8 |     96.6% |572, 998-1005, 1081-1082, 1207, 1424, 1457, 1462, 1502 |
| src/rememberstack/spine/retrieval\_eligibility.py                                              |       40 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/review.py                                                              |      163 |       14 |       48 |       14 |     86.7% |124, 174, 214, 249-\>259, 333-336, 379, 381, 388, 448, 452, 467, 476, 500, 751 |
| src/rememberstack/spine/section\_history.py                                                    |      208 |        4 |       54 |        4 |     96.9% |289, 418, 468, 613 |
| src/rememberstack/spine/section\_index\_backfill.py                                            |       73 |        7 |       10 |        3 |     88.0% |87, 106-112, 129-134, 153 |
| src/rememberstack/spine/selection\_catalog.py                                                  |       60 |        3 |       10 |        3 |     91.4% |198, 207, 210 |
| src/rememberstack/spine/settings.py                                                            |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/source\_provenance.py                                                  |       77 |        2 |       26 |        3 |     95.1% |49, 91, 124-\>127 |
| src/rememberstack/spine/storage\_capture\_catalog.py                                           |       79 |        3 |        6 |        3 |     92.9% |299, 311, 344 |
| src/rememberstack/spine/storage\_capture\_guard.py                                             |       75 |        7 |       14 |        7 |     84.3% |294, 296, 305, 307, 324, 331, 380 |
| src/rememberstack/spine/storage\_capture\_view.py                                              |      234 |      154 |       66 |        0 |     26.7% |59-60, 118-128, 137-152, 156-190, 196-211, 215-216, 220-223, 227-239, 245-246, 273-418, 423-434, 441-452, 457-467, 487-495, 502-506, 517-529 |
| src/rememberstack/spine/stored\_values.py                                                      |       46 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/supersession.py                                                        |       13 |        1 |        0 |        0 |     92.3% |        35 |
| src/rememberstack/spine/surface\_cost.py                                                       |      172 |       20 |       20 |        3 |     87.0% |170-171, 208, 233-238, 274-279, 283-293, 332-333 |
| src/rememberstack/spine/sync.py                                                                |       32 |        0 |        2 |        1 |     97.1% |   82-\>86 |
| src/rememberstack/spine/tags.py                                                                |      132 |        1 |       24 |        1 |     98.7% |       294 |
| src/rememberstack/spine/work\_ledger.py                                                        |      626 |       39 |      218 |       36 |     90.6% |105, 294, 296, 349, 351, 430, 432, 511, 513, 552, 573, 631, 633, 672, 686-\>701, 696, 712, 714, 776-783, 822, 886, 1033, 1059, 1072, 1125, 1135, 1152, 1200, 1376, 1387-\>1401, 1597, 1604, 1613, 1804-\>1799, 2042, 2104, 2241-\>2256 |
| src/rememberstack/surfaces/\_\_init\_\_.py                                                     |       14 |        2 |        0 |        0 |     85.7% |   101-102 |
| src/rememberstack/surfaces/consumption\_skill.py                                               |       42 |        3 |        8 |        2 |     90.0% |35, 65, 84 |
| src/rememberstack/surfaces/cost\_export\_api.py                                                |      112 |       37 |       24 |        1 |     63.2% |121-125, 146-162, 167-192, 201 |
| src/rememberstack/surfaces/direct\_admission.py                                                |      134 |        1 |       46 |        2 |     98.3% |167, 174-\>exit |
| src/rememberstack/surfaces/graph\_queries.py                                                   |      404 |       34 |      132 |       31 |     87.5% |88, 106, 108, 110, 139, 161, 344, 403, 405, 456-457, 470, 473, 482, 516-\>519, 713, 719, 753-758, 811, 815, 824, 863, 887, 925, 957, 973, 1075, 1077, 1143, 1157, 1168, 1182, 1184 |
| src/rememberstack/surfaces/http\_api.py                                                        |     1217 |       51 |      278 |       15 |     94.9% |537, 904, 953, 1631-1637, 1693-1699, 1706-1734, 1832, 1946, 2034-2035, 2226, 2319, 2398-2399, 2572, 2619-\>2623, 2679, 2685-2686, 2793-2804, 2836, 2838, 2867, 2961, 2968, 3297-3298, 3385, 3636, 3728-\>3731, 3746-3747, 3792, 3836-3840 |
| src/rememberstack/surfaces/mcp.py                                                              |      344 |       20 |       66 |        6 |     93.7% |291, 309-310, 346-347, 371-372, 622, 637-638, 653-654, 750, 760-763, 774-777, 793-798, 829 |
| src/rememberstack/surfaces/operation\_executor.py                                              |       57 |        1 |        8 |        1 |     96.9% |       176 |
| src/rememberstack/surfaces/operation\_surface.py                                               |      145 |       15 |       68 |        9 |     86.9% |201, 213, 223, 236-240, 249, 258-259, 276, 282, 285, 287 |
| src/rememberstack/surfaces/query\_engine.py                                                    |     1756 |      149 |      528 |       76 |     89.0% |290, 295-302, 304, 360-361, 588, 600-609, 680-685, 802, 844, 889, 905, 911-\>907, 979, 992-996, 1036, 1040, 1209, 1303-1306, 1351, 1354, 1356, 1370, 1420, 1755, 1769-1771, 1790-1799, 1808, 1835-1836, 1872, 1883, 1900-1902, 1926, 2081, 2098, 2100-2103, 2212, 2320, 2329, 2376, 2400, 2523-2526, 2571-2575, 2657, 2805-2809, 2889, 2946, 2993, 3013-3015, 3052, 3072-\>3074, 3075, 3114, 3135, 3174, 3221, 3306, 3380-\>3382, 3383, 3717-3744, 3797-3825, 3859, 3896, 3979, 4072-4085, 4090-\>4103, 4244, 4246, 4270-4274, 4324, 4421, 4492, 4506-4513, 4550, 4557, 4580, 4625, 4627, 4635, 4649, 4679, 4721, 4734, 4773, 4775, 4793, 4836, 4968, 5272, 5276, 5593, 5678, 6588 |
| src/rememberstack/surfaces/query\_sandbox/\_\_init\_\_.py                                      |       21 |       14 |        6 |        0 |     25.9% |     50-66 |
| src/rememberstack/surfaces/query\_sandbox/audit.py                                             |       92 |        6 |       14 |        3 |     91.5% |109-\>116, 153-154, 157-158, 203, 207 |
| src/rememberstack/surfaces/query\_sandbox/bridge.py                                            |      301 |       25 |       98 |       15 |     89.0% |221, 229-230, 237, 283, 299, 313, 362, 437, 470, 570, 666, 682, 705, 717-718, 803, 829, 912, 921-926 |
| src/rememberstack/surfaces/query\_sandbox/discovery.py                                         |      106 |        3 |       24 |        3 |     95.4% |117, 179, 227 |
| src/rememberstack/surfaces/query\_sandbox/errors.py                                            |        5 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/examples.py                                          |       66 |        1 |        6 |        1 |     97.2% |       439 |
| src/rememberstack/surfaces/query\_sandbox/executor.py                                          |      395 |       26 |      126 |       20 |     90.8% |180, 219-220, 254-255, 260, 266, 273, 287-292, 401, 407, 418, 420, 422, 425-427, 442, 603, 623, 647-652, 809-\>exit, 968, 978-979 |
| src/rememberstack/surfaces/query\_sandbox/grammar.py                                           |      755 |       54 |      302 |       36 |     90.4% |260, 264, 269, 403, 428, 476, 580-\>579, 612, 629-630, 633-642, 665, 748, 754, 806, 810-811, 818, 828, 926, 932-941, 955-958, 964-\>961, 1008-\>1006, 1079-\>1081, 1099, 1123-\>1127, 1143-1144, 1147, 1173-\>1171, 1180, 1228, 1275-\>1281, 1311, 1317-1323, 1329-1330, 1334-1337, 1386, 1511-\>1513, 1534-\>1536, 1570, 1617 |
| src/rememberstack/surfaces/query\_sandbox/layers.py                                            |       38 |        2 |       14 |        2 |     92.3% |105-\>110, 108-109, 110-\>99 |
| src/rememberstack/surfaces/query\_sandbox/limits.py                                            |       23 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/nomination.py                                        |      286 |       24 |       98 |       15 |     89.3% |204-205, 210, 291, 489-490, 554, 556, 558, 671-677, 683, 700-701, 735, 757-758, 764, 796-797, 820-\>822, 843, 870 |
| src/rememberstack/surfaces/query\_sandbox/open\_query.py                                       |       63 |        3 |       10 |        2 |     93.2% |75, 150, 210 |
| src/rememberstack/surfaces/query\_sandbox/result.py                                            |       70 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/saved\_queries.py                                    |      585 |       64 |      240 |       56 |     84.7% |207, 225, 288, 438, 480, 486, 491, 525, 565, 576, 584, 622, 699, 755, 761, 777, 822-\>831, 883, 898, 981, 1010, 1033, 1188, 1266, 1438-\>1440, 1547, 1552, 1629, 1781, 1787, 1807, 1820, 1825, 1834-1845, 1852, 1862, 1868, 1878, 1885, 1902, 1908-1913, 1919, 1940, 1942, 1945, 1965, 2015, 2020, 2037-2042, 2045, 2049, 2053, 2063, 2098, 2115-\>2119, 2130, 2158-2160 |
| src/rememberstack/surfaces/route\_scope.py                                                     |       25 |        0 |       14 |        0 |    100.0% |           |
| src/rememberstack/workers/\_\_init\_\_.py                                                      |       77 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/workers/base.py                                                              |      329 |       15 |       94 |        8 |     94.6% |89, 95, 102, 109, 112-\>114, 395-405, 407-416, 438, 565, 655, 800, 932-934 |
| src/rememberstack/workers/corpus\_export.py                                                    |       79 |        0 |       24 |        0 |    100.0% |           |
| src/rememberstack/workers/corpus\_publication.py                                               |      256 |       14 |       96 |       12 |     92.6% |99, 193-\>189, 220, 231-232, 247, 314, 316, 376, 382-\>exit, 387, 400-\>402, 456, 458-459, 465-466, 486-\>488 |
| src/rememberstack/workers/discard.py                                                           |       39 |        3 |        8 |        2 |     89.4% |51, 69, 71 |
| src/rememberstack/workers/e0.py                                                                |     1022 |       70 |      296 |       44 |     91.0% |311, 349, 460, 477-\>487, 503, 566-568, 793, 994, 1053, 1058, 1076-1088, 1184, 1189, 1201-\>1210, 1225, 1235-\>1239, 1241-1244, 1432, 1437-1441, 1500-1504, 1583-1587, 1684, 1722, 1728, 1745, 1752, 1756-\>1758, 1760, 1765, 1784-1785, 1800-1801, 2166, 2367, 2369-2383, 2457, 2561-\>2560, 2567, 2577, 2693, 2737-2738, 2778, 2843, 2925, 2960, 3021, 3039, 3054, 3075-3077, 3107-3108, 3113, 3115, 3165-\>3170, 3171, 3178, 3186 |
| src/rememberstack/workers/e0\_crossref.py                                                      |       21 |        1 |        2 |        1 |     91.3% |        37 |
| src/rememberstack/workers/e0\_summary.py                                                       |      413 |       47 |      126 |       22 |     85.3% |358-359, 361-365, 432, 489, 510, 528, 537, 559, 561-563, 577-578, 583, 594, 616-620, 639-643, 658, 679, 690-694, 698-727, 759, 771, 778-779, 960, 971, 982, 999, 1011-1021 |
| src/rememberstack/workers/e1.py                                                                |      344 |       32 |      104 |       18 |     86.6% |310, 448, 473, 479-\>474, 481-484, 506-514, 578, 600, 626, 652-654, 668, 673, 705, 707, 733-\>735, 735-\>exit, 775-797, 844-847, 1134 |
| src/rememberstack/workers/e2.py                                                                |      619 |       41 |      226 |       31 |     90.8% |489, 501, 638, 658, 688, 701-704, 721, 739, 873-880, 1107, 1183, 1196, 1205, 1317, 1452-\>1454, 1532-\>1531, 1545-\>1549, 1567, 1609, 1729-1730, 1731-\>1763, 1733-\>1763, 1737, 1742, 1756, 1758-\>1763, 1891, 1910, 1985, 2036, 2050, 2063, 2096-2099, 2136-2138, 2226, 2263 |
| src/rememberstack/workers/e3.py                                                                |      268 |       18 |       76 |       12 |     90.7% |215, 230, 244, 270, 317, 382, 420, 460-476, 551, 591, 602, 695, 710-\>728 |
| src/rememberstack/workers/extraction\_references.py                                            |       96 |        7 |       30 |        6 |     89.7% |72-73, 97, 207, 242, 258, 260 |
| src/rememberstack/workers/fact\_window\_review.py                                              |       55 |        3 |       10 |        3 |     90.8% |65, 72, 168 |
| src/rememberstack/workers/forget.py                                                            |      185 |        6 |       42 |        3 |     96.0% |234-\>245, 318, 320, 392-393, 494-495 |
| src/rememberstack/workers/identity\_convergence.py                                             |       16 |        0 |        2 |        1 |     94.4% |   38-\>40 |
| src/rememberstack/workers/knowledge\_authored.py                                               |       77 |        5 |       16 |        3 |     91.4% |55, 108, 116, 127-128 |
| src/rememberstack/workers/knowledge\_driver.py                                                 |      331 |       55 |       94 |       11 |     79.3% |170-173, 232, 306-317, 549-564, 568, 644-664, 678, 682, 686, 694-700, 707-725, 749, 752-753, 755, 758-759, 787 |
| src/rememberstack/workers/knowledge\_fact\_sheet.py                                            |       41 |        2 |        2 |        1 |     93.0% |    31, 57 |
| src/rememberstack/workers/knowledge\_planner.py                                                |      137 |       13 |       20 |        7 |     87.3% |74, 108, 182, 205, 210, 212, 217, 245-252, 274-275 |
| src/rememberstack/workers/knowledge\_writer.py                                                 |      158 |       12 |       22 |       11 |     87.2% |81, 101, 153, 187, 204, 209, 211, 310, 347, 353, 355, 376 |
| src/rememberstack/workers/lane\_checkpoints.py                                                 |       25 |        2 |        0 |        0 |     92.0% |     48-49 |
| src/rememberstack/workers/operations.py                                                        |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/workers/p1.py                                                                |      139 |        4 |       32 |        6 |     94.2% |195, 202, 210, 267-\>248, 281-\>302, 413 |
| src/rememberstack/workers/provenance.py                                                        |       24 |        3 |        4 |        2 |     82.1% |34-\>41, 37, 43-44 |
| src/rememberstack/workers/reconcile.py                                                         |      354 |       26 |       96 |       19 |     89.6% |125-\>130, 179, 267-268, 275, 330, 338, 343-344, 373-374, 383, 409, 441, 448, 474-475, 481, 516, 521, 554-\>546, 556, 596-\>598, 609, 784-788, 1225, 1247 |
| src/rememberstack/workers/section\_orientation.py                                              |       48 |        4 |       18 |        4 |     87.9% |46, 83, 95, 97 |
| src/rememberstack/workers/stored\_values.py                                                    |       12 |        1 |        0 |        0 |     91.7% |        21 |
| src/rememberstack/workers/sync.py                                                              |       84 |        0 |       18 |        0 |    100.0% |           |
| **TOTAL**                                                                                      | **57854** | **3950** | **15526** | **2196** | **90.9%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/writeitai/remember-stack/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/writeitai/remember-stack/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/writeitai/remember-stack/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/writeitai/remember-stack/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fwriteitai%2Fremember-stack%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/writeitai/remember-stack/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.
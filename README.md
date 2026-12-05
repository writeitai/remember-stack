# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/writeitai/remember-stack/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                                                           |    Stmts |     Miss |   Branch |   BrPart |     Cover |   Missing |
|----------------------------------------------------------------------------------------------- | -------: | -------: | -------: | -------: | --------: | --------: |
| src/remember/\_\_init\_\_.py                                                                   |       89 |        5 |        0 |        0 |     94.4% |     93-97 |
| src/remember/\_\_main\_\_.py                                                                   |        5 |        5 |        2 |        0 |      0.0% |      3-10 |
| src/remember/\_timestamps.py                                                                   |       31 |        4 |        4 |        0 |     88.6% |22-23, 37-38 |
| src/remember/account\_types.py                                                                 |       25 |        0 |        0 |        0 |    100.0% |           |
| src/remember/cli.py                                                                            |     1268 |       99 |      352 |       44 |     90.3% |140, 224-236, 255, 274-\>276, 282, 298, 302-306, 371-\>exit, 374-\>378, 383-390, 400-402, 408-415, 439, 449-\>451, 475, 481, 506-508, 516, 519, 526, 554, 617, 627-628, 635, 646, 675, 734, 748-749, 757-759, 765-767, 789-801, 803, 814, 828-829, 846-847, 866-867, 873-874, 882, 1054, 1058-1059, 1097-\>1101, 1192-1193, 1202, 1227, 1341, 1405, 1443, 1459, 1478-1481, 1539, 1559, 1603-\>1608, 1630, 1641-1643, 1658-1660, 1692-1700, 1785, 1827, 1839, 2947-2951 |
| src/remember/cli\_output.py                                                                    |       32 |        0 |        2 |        0 |    100.0% |           |
| src/remember/client.py                                                                         |      901 |       63 |      316 |       50 |     90.4% |239, 300-301, 307-308, 336, 338, 340, 342, 371, 402, 413-415, 447, 468, 490, 511, 537, 590, 621-\>623, 624, 626, 630, 661, 669-671, 900, 958, 968, 982, 1045, 1084, 1092, 1095, 1122, 1588, 1646, 1682-\>1686, 1761-\>1763, 1850, 1857, 1859, 1862, 1895, 1917, 1960, 2088, 2104, 2106, 2108-\>2110, 2286, 2323, 2356-2357, 2371, 2392-2393, 2479, 2532-\>2534, 2535-2536, 2554, 2560, 2587, 2590-2592 |
| src/remember/connection.py                                                                     |      192 |       10 |       46 |        5 |     93.7% |108, 110, 283-284, 346, 365-366, 368-\>370, 405, 408-409 |
| src/remember/credentials.py                                                                    |      207 |       35 |       46 |       13 |     77.9% |67-69, 110, 118, 120, 161-164, 165-\>174, 168-169, 181, 234, 236, 249-\>exit, 258, 275-277, 283-286, 293, 308, 318-320, 340-348, 385-386 |
| src/remember/errors.py                                                                         |       83 |        0 |       16 |        0 |    100.0% |           |
| src/remember/http\_routes.py                                                                   |        5 |        0 |        0 |        0 |    100.0% |           |
| src/remember/issuer.py                                                                         |      261 |       33 |       56 |       12 |     85.8% |117-\>124, 122, 126, 146, 157-158, 179-180, 204, 215, 296, 306, 384-385, 389, 394-395, 425, 435-438, 447, 451, 465-466, 470, 475, 488-489, 524-527 |
| src/remember/login.py                                                                          |      215 |       23 |       62 |        8 |     88.8% |75-80, 144-\>148, 227-228, 233-234, 253-254, 276, 283, 294-295, 318, 324, 348-\>354, 350, 366-368, 370, 377-379 |
| src/remember/mcp\_bridge.py                                                                    |      241 |       24 |       94 |       18 |     87.5% |99, 102-106, 108-115, 140, 196, 199-\>201, 202-\>204, 254, 297, 312, 316, 321-\>exit, 338-339, 349, 373-\>375, 379, 382-\>exit, 389-390, 394-\>393, 403, 420, 423, 428, 435-436 |
| src/remember/mcp\_engine.py                                                                    |      192 |       10 |       52 |        8 |     92.6% |314, 357, 363, 365, 390, 395, 400, 426, 429-430 |
| src/remember/mcp\_http.py                                                                      |      210 |       31 |       46 |        7 |     85.2% |83, 105, 139, 171-172, 177-179, 235-236, 242-243, 251-254, 256-264, 314-315, 365-375, 386-398 |
| src/remember/mcp\_tools/\_\_init\_\_.py                                                        |       47 |        0 |        0 |        0 |    100.0% |           |
| src/remember/mcp\_tools/\_definitions.py                                                       |      136 |        0 |        8 |        0 |    100.0% |           |
| src/remember/mcp\_tools/\_documents.py                                                         |       46 |        1 |        6 |        1 |     96.2% |       117 |
| src/remember/mcp\_tools/\_errors.py                                                            |       97 |        4 |       44 |        4 |     94.3% |200, 210, 221, 223 |
| src/remember/mcp\_tools/\_memory.py                                                            |      387 |       43 |      134 |       25 |     85.8% |108, 110-118, 121, 208, 260, 360, 401, 583, 612, 674, 695, 711, 745-746, 762, 876-877, 938, 953-956, 973, 987, 1005-1006, 1016, 1027, 1038, 1128, 1142, 1241, 1245, 1249, 1263 |
| src/remember/mcp\_tools/\_query.py                                                             |       95 |        5 |       56 |        6 |     92.7% |37, 42, 55, 112-\>133, 126, 193 |
| src/remember/mcp\_tools/\_references.py                                                        |       48 |        4 |        8 |        2 |     89.3% |94, 117-120, 123 |
| src/remember/mcp\_tools/\_sections.py                                                          |       47 |        4 |        8 |        2 |     89.1% |81, 99-102, 105 |
| src/remember/mcp\_tools/\_tags.py                                                              |      113 |        6 |       30 |        3 |     93.7% |76, 78, 90, 110, 194-195 |
| src/remember/mcp\_tools/\_validate.py                                                          |       82 |        5 |       30 |        4 |     92.0% |50, 61, 114-115, 119 |
| src/remember/mime.py                                                                           |       10 |        0 |        2 |        0 |    100.0% |           |
| src/remember/models.py                                                                         |     1051 |       15 |       70 |        6 |     97.4% |41, 100-103, 516, 1381-1383, 1540-1542, 1622, 1818, 1820 |
| src/remember/mount.py                                                                          |      121 |        6 |       28 |        1 |     95.3% |141-142, 145, 172-174 |
| src/remember/query\_sandbox/\_\_init\_\_.py                                                    |        0 |        0 |        0 |        0 |    100.0% |           |
| src/remember/query\_sandbox/errors.py                                                          |       35 |        0 |        0 |        0 |    100.0% |           |
| src/remember/query\_sandbox/result.py                                                          |       70 |        0 |        0 |        0 |    100.0% |           |
| src/remember/retrieval.py                                                                      |       29 |        0 |        4 |        0 |    100.0% |           |
| src/remember/setup.py                                                                          |      427 |       39 |      142 |       11 |     90.2% |154-159, 322-324, 418-\>420, 431, 440-441, 453-458, 486-487, 490, 512-513, 515-516, 582-583, 587-588, 716-725, 768-769, 775, 891-892 |
| src/rememberstack/\_\_init\_\_.py                                                              |        9 |        5 |        0 |        0 |     44.4% |      8-12 |
| src/rememberstack/adapters/\_\_init\_\_.py                                                     |       58 |       12 |       14 |        6 |     75.0% |105-109, 115-117, 119-123, 125-129, 131-133, 135-137 |
| src/rememberstack/adapters/bounded\_postgres\_read.py                                          |       81 |        8 |       26 |        8 |     85.0% |26, 28, 47-\>49, 58, 82, 116, 126, 143, 156 |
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
| src/rememberstack/adapters/fsit\_storage\_capture.py                                           |      286 |       53 |       78 |       24 |     74.5% |37, 44, 84, 89, 293, 339, 358, 365, 368, 379, 386, 394, 400, 406-410, 415-418, 427, 438, 446, 454, 460, 470, 484, 513, 541-571, 579, 583, 587 |
| src/rememberstack/adapters/fsit\_storage\_capture\_transport.py                                |      273 |       48 |       46 |       16 |     79.9% |134, 146, 151-152, 158, 168, 198-199, 206, 209-210, 217, 239, 273-274, 277-281, 283, 323-324, 328, 334, 336-337, 344-346, 348-350, 360-361, 370, 385-386, 388, 391-392, 397-399, 410-411, 421-422, 424, 450 |
| src/rememberstack/adapters/generation\_recorder.py                                             |      134 |       17 |       14 |        4 |     85.8% |193-196, 211-231, 269-270, 288-\>290, 290-\>295, 299, 302-\>309 |
| src/rememberstack/adapters/managed/\_\_init\_\_.py                                             |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/managed/composite\_auth.py                                          |       22 |        2 |        4 |        0 |     92.3% |     53-54 |
| src/rememberstack/adapters/managed/perimeter\_trust.py                                         |      205 |       16 |       72 |       12 |     89.9% |122, 145, 169, 241, 246, 303-\>305, 348-349, 402, 434-435, 437, 444-445, 458, 482, 493, 501-\>exit |
| src/rememberstack/adapters/managed/signed\_token\_auth.py                                      |      136 |        1 |       62 |        1 |     99.0% |       170 |
| src/rememberstack/adapters/openai\_decisions.py                                                |      208 |       30 |       86 |       24 |     81.0% |73, 78, 105, 109, 143-144, 149-155, 159-167, 198, 207, 209, 226-\>242, 232, 258, 270, 275, 282-\>288, 315, 318, 328, 332, 337, 342, 357, 361, 391, 396 |
| src/rememberstack/adapters/openrouter.py                                                       |     1038 |       60 |      444 |       35 |     93.5% |101-102, 279, 711-712, 722, 741-746, 843-857, 918, 932, 953-956, 957-\>966, 962-\>966, 965, 1256, 1273, 1283, 1284-\>1286, 1316, 1337-1338, 1398-\>1388, 1436, 1453, 1457, 1459-\>1463, 1461, 1495-1496, 1514, 1528-1529, 1530-\>1533, 1709-1710, 1712, 1734-1735, 1804, 1809, 1830, 1991-1992, 2013-2014, 2016, 2020-\>2022, 2023-\>2032, 2036, 2061-2062, 2064, 2083, 2241-2242, 2246, 2289, 2313 |
| src/rememberstack/adapters/p1\_ranked.py                                                       |      195 |        8 |       56 |        5 |     94.8% |288, 347-349, 359-\>419, 381-382, 384, 473 |
| src/rememberstack/adapters/postgres\_p1.py                                                     |      760 |       70 |      228 |       38 |     87.4% |258, 298, 311-330, 344, 373, 406, 444, 484, 587, 661, 811-\>813, 975-978, 1053, 1091, 1132, 1134, 1222, 1236, 1260, 1269, 1380, 1408, 1749, 1774, 1864-1867, 2012, 2017, 2024-2028, 2148, 2263-2279, 2299, 2321, 2357-2372, 2401, 2420, 2469, 2616, 2632, 2679, 2727, 2733-2734, 2753 |
| src/rememberstack/adapters/provider\_identity.py                                               |       55 |        0 |       14 |        0 |    100.0% |           |
| src/rememberstack/adapters/routed.py                                                           |       19 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/\_\_init\_\_.py                                            |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/control\_plane\_spend\_lease.py                            |      102 |       16 |       42 |        8 |     83.3% |66-67, 132, 155-164, 173, 175, 178-179, 181, 189-190, 195 |
| src/rememberstack/adapters/selfhost/git.py                                                     |      335 |       14 |       94 |       11 |     94.2% |103, 144, 149-\>162, 226-\>234, 339-\>341, 358, 370-\>374, 565, 663-665, 680-682, 698, 774-\>769, 787-788, 849 |
| src/rememberstack/adapters/selfhost/hashed\_bearer\_auth.py                                    |       47 |        8 |       12 |        4 |     79.7% |27, 46, 64-65, 70, 73-74, 76 |
| src/rememberstack/adapters/selfhost/managed\_metering.py                                       |       84 |       11 |       20 |        4 |     85.6% |51-52, 69, 111, 144-145, 156-157, 158-\>165, 174-175, 177 |
| src/rememberstack/adapters/selfhost/minio.py                                                   |      533 |       37 |      194 |       31 |     89.3% |249, 251, 268-\>exit, 300, 354, 358, 373-\>381, 434, 455-\>454, 459-460, 519-\>511, 586, 597, 598-\>595, 611, 615, 643-647, 651-655, 669, 673-\>672, 675, 685-\>673, 690-691, 701-702, 705, 736-\>exit, 754-761, 766, 803, 807, 816-817, 838-\>exit, 1146, 1173, 1212 |
| src/rememberstack/adapters/selfhost/mounts.py                                                  |       28 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/object\_store.py                                           |      185 |        6 |       72 |        8 |     94.6% |123-\>exit, 205-\>207, 247, 249, 256, 258, 264, 267 |
| src/rememberstack/adapters/selfhost/projection.py                                              |       19 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/adapters/selfhost/queue.py                                                   |      122 |        8 |       30 |        3 |     92.8% |118, 189, 210-214, 226 |
| src/rememberstack/adapters/selfhost/telemetry.py                                               |       43 |        1 |        6 |        1 |     95.9% |        58 |
| src/rememberstack/adapters/selfhost/watcher.py                                                 |       31 |        1 |       10 |        1 |     95.1% |        39 |
| src/rememberstack/adapters/sentry.py                                                           |       87 |        9 |       32 |        7 |     86.6% |127-\>exit, 172-178, 205-\>213, 207-\>213, 210, 219, 222, 225 |
| src/rememberstack/adapters/systemone.py                                                        |       49 |        7 |       12 |        1 |     86.9% |47, 113-118 |
| src/rememberstack/adapters/testing/\_\_init\_\_.py                                             |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/cost\_meter.py                                              |        4 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/model\_provider.py                                          |       35 |        1 |        4 |        1 |     94.9% |        50 |
| src/rememberstack/adapters/testing/profile\_refresher.py                                       |       15 |        2 |        0 |        0 |     86.7% |     25-26 |
| src/rememberstack/adapters/testing/queue.py                                                    |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/systemone.py                                                |       27 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/adapters/testing/telemetry.py                                                |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/adapters/typesafe.py                                                         |      189 |       11 |       60 |        5 |     92.8% |99-100, 282, 337-338, 358, 364-366, 384, 434 |
| src/rememberstack/adapters/vertex.py                                                           |      323 |       46 |       98 |       16 |     83.8% |210-245, 518-\>487, 565-573, 580-581, 583, 591-592, 600-603, 670, 684, 693, 695, 702, 709, 712, 714, 752, 761-\>749, 763-\>765, 767-769, 797, 819 |
| src/rememberstack/client.py                                                                    |       12 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/\_\_init\_\_.py                                                         |      103 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/assured\_operation\_linter.py                                           |       33 |        4 |       18 |        4 |     84.3% |58, 81, 88, 93 |
| src/rememberstack/core/blockizer.py                                                            |      116 |        6 |       42 |        6 |     92.4% |114, 258, 273, 302, 308, 310 |
| src/rememberstack/core/chunker.py                                                              |       76 |        0 |       22 |        0 |    100.0% |           |
| src/rememberstack/core/concise\_adjudication.py                                                |      309 |        8 |      146 |       16 |     94.7% |74, 83-\>81, 87-\>85, 91-\>89, 132, 145, 212-\>222, 302-\>305, 342-\>347, 356, 416, 422, 425-\>430, 461-\>463, 505, 600 |
| src/rememberstack/core/consumption\_skill.py                                                   |       77 |        0 |       10 |        1 |     98.9% | 304-\>306 |
| src/rememberstack/core/content\_detection.py                                                   |      415 |       31 |      186 |       20 |     89.9% |112, 187, 221, 232-235, 244, 348, 369, 375-377, 386-\>402, 402-\>428, 419-\>428, 466, 469, 478, 493, 517, 522, 524, 673-680, 689, 771, 808 |
| src/rememberstack/core/context\_references.py                                                  |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/conversion.py                                                           |      100 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/core\_manifest.py                                                       |       21 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/corpus\_export.py                                                       |      219 |        4 |       68 |        4 |     97.2% |122, 324, 547, 665 |
| src/rememberstack/core/corpus\_reader.py                                                       |      127 |        7 |       58 |        7 |     92.4% |107, 108-\>101, 118, 125, 129-130, 157, 213 |
| src/rememberstack/core/cursor\_scope.py                                                        |       18 |        5 |        6 |        0 |     62.5% |     40-44 |
| src/rememberstack/core/document\_filters.py                                                    |      112 |        2 |       32 |        0 |     98.6% |   148-149 |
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
| src/rememberstack/core/hosted\_embedding\_ceiling.py                                           |       40 |        1 |        8 |        1 |     95.8% |        42 |
| src/rememberstack/core/knowledge\_authored.py                                                  |      170 |       23 |       72 |       12 |     85.5% |116-117, 141, 160, 167, 172-173, 185, 193-196, 216-217, 223, 233-234, 239, 245-246, 250, 252, 255, 261-\>263 |
| src/rememberstack/core/knowledge\_compile.py                                                   |      106 |       11 |       52 |        7 |     86.1% |39, 44, 129, 131, 170-172, 184-186, 202 |
| src/rememberstack/core/knowledge\_fact\_sheet.py                                               |       77 |        5 |       30 |        5 |     90.7% |40, 82, 101, 149, 218 |
| src/rememberstack/core/knowledge\_hashing.py                                                   |       17 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/knowledge\_planner.py                                                   |       33 |        4 |       14 |        4 |     83.0% |33, 35, 48, 50 |
| src/rememberstack/core/knowledge\_writer.py                                                    |       71 |        1 |       30 |        1 |     98.0% |        24 |
| src/rememberstack/core/managed\_tokens.py                                                      |       34 |        2 |        6 |        2 |     90.0% |    44, 48 |
| src/rememberstack/core/metering.py                                                             |       48 |        0 |        8 |        0 |    100.0% |           |
| src/rememberstack/core/object\_keys.py                                                         |       10 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/object\_transfer.py                                                     |       23 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/core/open\_query\_prose.py                                                   |       20 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/oversized\_chunks.py                                                    |      130 |        4 |       50 |        5 |     95.0% |194, 209-\>exit, 221, 223, 262 |
| src/rememberstack/core/ranking.py                                                              |       66 |        8 |       20 |        6 |     83.7% |60, 125, 127, 166, 178-179, 186, 197 |
| src/rememberstack/core/section\_snap.py                                                        |       63 |        3 |       26 |        3 |     93.3% |122, 177, 203 |
| src/rememberstack/core/selection\_references.py                                                |      149 |       11 |       50 |       11 |     88.9% |117, 126, 138, 233, 235, 246, 267, 358, 361, 365, 368 |
| src/rememberstack/core/source\_origins.py                                                      |       45 |        0 |       10 |        0 |    100.0% |           |
| src/rememberstack/core/source\_passages.py                                                     |      175 |       17 |       68 |       12 |     87.2% |56, 151, 166, 191, 218, 275, 300, 305, 315, 320, 354, 357-358, 365-367, 410 |
| src/rememberstack/core/storage\_capture.py                                                     |      127 |       17 |       62 |       17 |     82.0% |107, 165, 167, 170, 175, 177, 181, 189, 191, 193, 196, 198, 200, 202, 214, 251, 260 |
| src/rememberstack/core/storage\_routing.py                                                     |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/core/structure\_skeleton.py                                                  |      368 |        9 |      144 |       12 |     95.9% |170, 216-\>218, 242, 245, 518, 520, 565-\>567, 644, 797-\>796, 865, 867, 930 |
| src/rememberstack/core/temporal.py                                                             |       78 |        5 |       38 |        5 |     91.4% |55, 88, 120, 143, 156 |
| src/rememberstack/core/text\_origin.py                                                         |       24 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/core/text\_scope.py                                                          |       67 |        1 |       12 |        1 |     97.5% |       119 |
| src/rememberstack/eval/\_\_init\_\_.py                                                         |       17 |        2 |        2 |        1 |     84.2% |  147, 156 |
| src/rememberstack/eval/consumption.py                                                          |       43 |        2 |        8 |        2 |     92.2% |    82, 85 |
| src/rememberstack/eval/contradiction.py                                                        |       45 |        1 |       10 |        1 |     96.4% |       111 |
| src/rememberstack/eval/harness.py                                                              |       41 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/eval/lifecycle.py                                                            |       57 |        2 |        8 |        2 |     93.8% |   71, 178 |
| src/rememberstack/eval/operational\_scale.py                                                   |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/eval/resolution.py                                                           |       76 |        1 |       16 |        1 |     97.8% |       311 |
| src/rememberstack/eval/retrieval\_spikes.py                                                    |       16 |       16 |        0 |        0 |      0.0% |      3-41 |
| src/rememberstack/eval/skeleton.py                                                             |       73 |        7 |       26 |        7 |     85.9% |100, 109, 128, 151, 186, 189, 220 |
| src/rememberstack/llm/\_\_init\_\_.py                                                          |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/\_\_init\_\_.py                                                        |      388 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/adjudication.py                                                        |       29 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/assured\_operations.py                                                 |       67 |        1 |        2 |        1 |     97.1% |       130 |
| src/rememberstack/model/auth.py                                                                |       42 |        0 |        8 |        0 |    100.0% |           |
| src/rememberstack/model/blocks.py                                                              |       28 |        2 |        4 |        2 |     87.5% |    41, 47 |
| src/rememberstack/model/chunks.py                                                              |      113 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/claims.py                                                              |      142 |        1 |       12 |        1 |     98.7% |       179 |
| src/rememberstack/model/client.py                                                              |       58 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/component\_version.py                                                  |       65 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/model/concise\_adjudication.py                                               |       61 |        6 |       16 |        6 |     84.4% |52, 114, 126, 131, 139, 141 |
| src/rememberstack/model/consumption.py                                                         |       29 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/content\_detection.py                                                  |        4 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/conversion.py                                                          |      179 |       10 |       26 |        4 |     91.2% |116, 211, 249, 320, 348-350, 368-370 |
| src/rememberstack/model/deployment.py                                                          |       16 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/document\_metadata.py                                                  |       26 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/documents.py                                                           |      164 |        3 |        6 |        2 |     97.1% |151, 153, 307 |
| src/rememberstack/model/envelope.py                                                            |      240 |        2 |       10 |        2 |     98.4% |  109, 733 |
| src/rememberstack/model/evaluation.py                                                          |       27 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/fact\_application.py                                                   |       61 |        6 |       16 |        6 |     84.4% |32, 97, 109, 116, 124, 126 |
| src/rememberstack/model/fact\_windows.py                                                       |       60 |        4 |       28 |        4 |     90.9% |80, 85, 90, 119 |
| src/rememberstack/model/forget.py                                                              |       31 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/git.py                                                                 |        6 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/identity.py                                                            |        2 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/knowledge.py                                                           |      369 |       23 |       38 |       13 |     89.2% |216, 255, 339, 351, 370, 382, 412, 571, 588, 616-627, 639-641, 670, 685, 706, 753 |
| src/rememberstack/model/knowledge\_authored.py                                                 |      135 |        2 |        8 |        1 |     97.9% |   29, 192 |
| src/rememberstack/model/knowledge\_planner.py                                                  |      212 |       15 |       32 |       11 |     88.5% |47, 106, 139, 145, 160, 189, 194, 196, 238, 275-277, 291, 312, 379 |
| src/rememberstack/model/lifecycle.py                                                           |       15 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/metering.py                                                            |      239 |       11 |       36 |       11 |     92.0% |112, 138, 140, 170, 217, 227, 264, 269, 382, 392, 398 |
| src/rememberstack/model/model\_provider.py                                                     |       53 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/mounts.py                                                              |       10 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/object\_store.py                                                       |       41 |        0 |       14 |        0 |    100.0% |           |
| src/rememberstack/model/occurrence\_provenance.py                                              |      181 |       11 |       50 |        8 |     91.8% |150-151, 165, 168-\>174, 197, 280, 299-300, 370, 415, 433, 451 |
| src/rememberstack/model/operational\_scale.py                                                  |       25 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/operations.py                                                          |       56 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/processing.py                                                          |       98 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/processing\_layers.py                                                  |       76 |        0 |       22 |        0 |    100.0% |           |
| src/rememberstack/model/provider\_cost.py                                                      |       51 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/model/queue.py                                                               |       49 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/model/relations.py                                                           |       44 |        0 |        4 |        0 |    100.0% |           |
| src/rememberstack/model/resolution.py                                                          |       46 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/model/retrieval\_spikes.py                                                   |       26 |        7 |        2 |        0 |     67.9% | 49-56, 61 |
| src/rememberstack/model/route\_custody.py                                                      |      195 |        8 |       46 |        3 |     95.4% |259-\>261, 262-263, 336, 345, 393, 424-425, 432 |
| src/rememberstack/model/sections.py                                                            |      190 |        3 |       10 |        3 |     97.0% |293, 297, 303 |
| src/rememberstack/model/spend\_lease.py                                                        |      125 |        1 |       36 |        1 |     98.8% |       146 |
| src/rememberstack/model/storage\_capture.py                                                    |      110 |        0 |        0 |        0 |    100.0% |           |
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
| src/rememberstack/ports/p1\_index.py                                                           |      118 |        1 |       18 |        1 |     98.5% |       321 |
| src/rememberstack/ports/postgres\_read.py                                                      |       11 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/profile\_refresher.py                                                  |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/purge.py                                                               |       24 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/queue.py                                                               |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/storage\_capture.py                                                    |       18 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/systemone.py                                                           |        8 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/ports/telemetry.py                                                           |        7 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/profiles/\_\_init\_\_.py                                                     |        7 |        1 |        2 |        1 |     77.8% |        20 |
| src/rememberstack/profiles/managed\_storage\_capture.py                                        |      431 |      254 |      160 |        4 |     32.3% |142-159, 190, 240-248, 257-328, 332-344, 352-366, 377-419, 427-438, 453-456, 465-529, 549-598, 619-643, 649-672, 690-801, 805-820, 824-832, 847-857, 872-943, 954-971, 981-992, 1010, 1016, 1029, 1032, 1057, 1064-1068, 1073 |
| src/rememberstack/profiles/selfhost.py                                                         |     1017 |      158 |      224 |       28 |     83.2% |319, 354, 364, 378, 388, 392, 396, 451, 476, 619-620, 739, 768, 778, 888-918, 985, 1129, 1167, 1306-1324, 1331-1462, 1481, 1512, 1700-1709, 1722-1758, 1766-1778, 1794-1808, 1854, 1859, 1935-1937, 1997, 2232, 2250-2254, 2282-2319, 2327, 2331, 2346, 2354, 2461, 2503, 2720 |
| src/rememberstack/profiles/selfhost\_forget.py                                                 |       68 |       10 |        4 |        1 |     81.9% |124-127, 131, 140, 147, 169-179, 183 |
| src/rememberstack/profiles/selfhost\_operations.py                                             |       61 |       20 |        4 |        1 |     64.6% |43, 60-63, 93-124, 136-137 |
| src/rememberstack/profiles/storage\_capture\_batch.py                                          |      140 |       28 |       32 |        2 |     79.1% |72-101, 120-121, 199, 228, 238 |
| src/rememberstack/profiles/storage\_capture\_profile.py                                        |       97 |        4 |       12 |        4 |     92.7% |274, 286, 343, 401 |
| src/rememberstack/spine/\_\_init\_\_.py                                                        |       55 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/apply\_fact\_decision.py                                               |      143 |       12 |       38 |        3 |     89.5% |53, 81, 234-259 |
| src/rememberstack/spine/assured\_operations.py                                                 |       88 |        3 |        8 |        1 |     95.8% | 40-41, 93 |
| src/rememberstack/spine/backfill.py                                                            |       28 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/catalog\_contract.py                                                   |      161 |       24 |       74 |       24 |     79.6% |556, 581, 594, 649, 668, 696, 709, 750, 763, 778, 800, 824, 841, 852, 872, 928, 968, 970, 972, 974, 976, 978, 980, 1032 |
| src/rememberstack/spine/chunk\_catalog.py                                                      |      171 |        7 |       46 |        8 |     93.1% |59, 118-\>exit, 193-\>201, 198-200, 230, 344, 368, 420-\>400, 460 |
| src/rememberstack/spine/chunk\_reuse.py                                                        |       23 |        1 |        4 |        1 |     92.6% |        46 |
| src/rememberstack/spine/claim\_catalog.py                                                      |      150 |       12 |       48 |       10 |     87.9% |68, 162, 180, 202, 222, 256, 264, 326, 343-345, 639 |
| src/rememberstack/spine/component\_versions.py                                                 |       56 |        3 |       12 |        3 |     91.2% |102, 119, 187 |
| src/rememberstack/spine/consumption.py                                                         |       20 |        1 |        2 |        1 |     90.9% |        32 |
| src/rememberstack/spine/corpus\_export.py                                                      |       30 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/corpus\_publication.py                                                 |      134 |       15 |       28 |        8 |     84.6% |82, 123, 129-132, 154-155, 159, 241-\>exit, 250-253, 299, 336-342, 364, 391-\>366 |
| src/rememberstack/spine/cost\_export.py                                                        |      212 |       15 |       40 |        8 |     90.9% |96, 192, 283, 302-303, 336, 344-345, 359, 377, 387-388, 390, 397, 430 |
| src/rememberstack/spine/deployment\_bootstrap.py                                               |       84 |        1 |       20 |        1 |     98.1% |       245 |
| src/rememberstack/spine/document\_bindings.py                                                  |      105 |        7 |       34 |        7 |     89.9% |91-\>109, 112-\>114, 118, 152, 162, 169, 174-175, 220 |
| src/rememberstack/spine/document\_catalog.py                                                   |      262 |        6 |       46 |        6 |     96.1% |525, 624, 653, 870, 881-\>921, 991-999 |
| src/rememberstack/spine/document\_inventory.py                                                 |       53 |        1 |        6 |        1 |     96.6% |       262 |
| src/rememberstack/spine/document\_metadata.py                                                  |       72 |        3 |       18 |        3 |     93.3% |112, 152, 274 |
| src/rememberstack/spine/document\_references.py                                                |      489 |       24 |      166 |       25 |     92.2% |112, 200, 212, 222, 399, 403-\>397, 454, 456, 458, 474-\>476, 492, 506, 582, 613, 692, 708, 771-\>779, 892, 920-925, 965, 1089, 1141, 1142-\>1146, 1145, 1150 |
| src/rememberstack/spine/document\_search.py                                                    |      328 |        3 |       92 |        4 |     98.3% |588, 592-\>583, 821, 1302 |
| src/rememberstack/spine/effective\_time.py                                                     |      128 |        1 |       38 |        1 |     98.8% |        95 |
| src/rememberstack/spine/entity\_eligibility.py                                                 |       29 |        3 |       12 |        3 |     85.4% |48, 60, 89 |
| src/rememberstack/spine/entity\_registry.py                                                    |       49 |        6 |        4 |        1 |     83.0% |64-\>84, 121, 125-131 |
| src/rememberstack/spine/extension\_packs.py                                                    |       40 |        1 |       16 |        1 |     96.4% |       119 |
| src/rememberstack/spine/fact\_adjudication.py                                                  |      331 |       21 |      110 |       24 |     89.8% |345, 355, 356-\>310, 442-443, 446, 448, 508, 523-\>530, 544, 548, 552, 605-\>610, 606-\>605, 616-\>670, 628-\>632, 629-\>628, 642, 646-\>670, 684-685, 717, 817, 832, 845, 847, 911, 961-962, 1045-\>1064 |
| src/rememberstack/spine/fact\_application\_inputs.py                                           |      126 |        7 |       40 |        8 |     91.0% |66, 94, 187, 264, 293, 442, 533, 537-\>534 |
| src/rememberstack/spine/fact\_applications.py                                                  |      138 |        6 |       40 |        6 |     93.3% |134, 161, 256, 264, 320, 662 |
| src/rememberstack/spine/fact\_catalog.py                                                       |      167 |       27 |       24 |        4 |     81.7% |51, 66, 90-91, 104-\>exit, 158, 344-\>346, 369, 380-389, 395-396, 414-415, 439-458, 464-476, 507-518 |
| src/rememberstack/spine/fact\_graph\_contract.py                                               |       50 |        0 |       18 |        0 |    100.0% |           |
| src/rememberstack/spine/fact\_window\_review.py                                                |      174 |        8 |       40 |        7 |     93.0% |193, 209, 269, 304, 394-403, 500, 575 |
| src/rememberstack/spine/forget.py                                                              |      365 |       10 |       52 |        5 |     95.9% |135, 214-219, 404-405, 546-547, 634-\>exit, 1098 |
| src/rememberstack/spine/graph\_catalog.py                                                      |       92 |       13 |       34 |       11 |     81.0% |95-98, 110, 148, 152-\>154, 156, 197, 280-281, 284, 301-302, 314, 393 |
| src/rememberstack/spine/identity\_convergence.py                                               |      926 |       21 |      320 |       18 |     96.9% |198, 1028, 1153-\>1155, 1176-\>1203, 1202, 1249-\>1248, 1597-\>1592, 1660-\>1662, 1717-1724, 1738, 1746-1748, 1983, 2035-2036, 2038, 2180, 2282-\>2288, 2292-2298, 2404, 2457, 2557, 2569-\>2559 |
| src/rememberstack/spine/identity\_merges.py                                                    |      108 |        6 |       24 |        6 |     90.9% |96, 99, 125, 180, 251, 316 |
| src/rememberstack/spine/knowledge.py                                                           |     1306 |      115 |      474 |      100 |     87.4% |155, 170, 241, 251, 279, 285-\>exit, 298, 309, 321, 325, 379, 421, 455, 516-521, 559, 627-636, 651, 670, 698-\>694, 765, 779, 964, 994, 1096, 1121, 1155, 1257, 1308, 1344, 1353, 1408, 1428, 1459, 1513, 1542, 1547, 1549, 1551, 1607, 1609, 1611, 1613, 1615, 1632, 1639, 1643, 1674, 1685, 1687-\>1705, 1744, 1860, 1889, 1907, 1932-1938, 2044-2047, 2156, 2180, 2203, 2244, 2251, 2253-2254, 2261, 2274, 2299-2312, 2373, 2407, 2425, 2435, 2462, 2464, 2468, 2477, 2502, 2530, 2659, 2670, 2674, 2691, 2694, 2766, 2797, 2814, 2842, 2866, 2872-\>2883, 2883-\>2894, 2919, 2935, 3012-\>3017, 3041-3045, 3160, 3164-\>3177, 3177-\>3189, 3189-\>3196, 3232, 3255-3261, 3302-\>3312, 3312-\>3325, 3440-3444, 3505-3514, 3550, 3660, 3679 |
| src/rememberstack/spine/lifecycle.py                                                           |      387 |        4 |       44 |        4 |     98.1% |184, 576, 615, 966 |
| src/rememberstack/spine/managed\_metering.py                                                   |      404 |       14 |      120 |       10 |     95.4% |221, 350, 352, 447, 450-\>463, 513, 577, 767-768, 776-777, 874, 897-\>908, 927-929 |
| src/rememberstack/spine/migrations/\_\_init\_\_.py                                             |        0 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/migrations/\_helpers.py                                                |      151 |        8 |       88 |        4 |     94.1% |163-168, 189-191, 198-\>202, 204-\>206 |
| src/rememberstack/spine/migrations/env.py                                                      |       69 |        2 |       14 |        3 |     94.0% |41, 61, 68-\>exit |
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
| src/rememberstack/spine/migrations/versions/p9\_40\_0061\_citation\_path\_projection.py        |       30 |        0 |        0 |        0 |    100.0% |           |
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
| src/rememberstack/spine/migrations/versions/p9\_55\_0076\_archive.py                           |      123 |        8 |       26 |        8 |     89.3% |175, 205, 232, 322, 344, 600, 609, 628 |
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
| src/rememberstack/spine/new\_work.py                                                           |       36 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/observation\_adjudication.py                                           |       98 |       27 |       18 |        5 |     65.5% |132, 148, 161, 201, 209-221, 251, 256, 261, 271, 281-296, 301-304, 319 |
| src/rememberstack/spine/operations.py                                                          |       84 |        1 |        4 |        1 |     97.7% |       170 |
| src/rememberstack/spine/pending\_processing\_quotes.py                                         |       13 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/perimeter\_state.py                                                    |       24 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/period\_adjudication.py                                                |      116 |        2 |       26 |        2 |     97.2% |  197, 676 |
| src/rememberstack/spine/postgres\_graph\_sql.py                                                |       20 |        0 |        2 |        0 |    100.0% |           |
| src/rememberstack/spine/processing\_layers.py                                                  |      362 |       14 |      122 |        8 |     95.0% |169-176, 411-412, 514-520, 642, 750, 751-\>758, 1000, 1061, 1197, 1211 |
| src/rememberstack/spine/profile\_refresher.py                                                  |      362 |       25 |      114 |       21 |     89.9% |137, 149-\>125, 151, 216, 227, 247, 270, 318-325, 383, 433-440, 447-448, 469-475, 584-\>586, 610, 679, 721, 771, 789, 807, 843, 898, 1007 |
| src/rememberstack/spine/provider\_cost.py                                                      |      394 |       26 |      136 |       22 |     90.6% |81, 84, 122-\>124, 180, 199, 258, 273, 303, 331, 352, 366-367, 437-439, 505, 512, 525, 527, 535, 545, 570, 578, 668, 750-\>exit, 900, 931, 941 |
| src/rememberstack/spine/query\_space/\_\_init\_\_.py                                           |       40 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/ast\_serializer.py                                        |       27 |        4 |       10 |        2 |     83.8% |77-78, 82, 102 |
| src/rememberstack/spine/query\_space/canonical.py                                              |       71 |        2 |       32 |        1 |     97.1% |   89, 137 |
| src/rememberstack/spine/query\_space/catalog.py                                                |       31 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/deletion\_matrix.py                                       |       80 |        2 |       18 |        1 |     96.9% |  579, 585 |
| src/rememberstack/spine/query\_space/manifest.py                                               |      192 |       18 |       48 |       13 |     87.1% |159, 657, 673, 719, 808, 814, 822, 892, 972, 989, 996-999, 1004, 1009, 1020, 1031, 1171, 1173 |
| src/rememberstack/spine/query\_space/quarantine.py                                             |       20 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/query\_space/source\_definitions.py                                    |      128 |        4 |       32 |        4 |     95.0% |216, 287, 290, 312 |
| src/rememberstack/spine/rank\_embed\_cache.py                                                  |      105 |       11 |       30 |        9 |     85.2% |44, 46, 48, 50, 89, 101, 125-127, 148-\>152, 175, 181 |
| src/rememberstack/spine/readiness.py                                                           |      265 |       25 |       96 |       12 |     87.5% |166, 401-\>407, 430-\>435, 695-703, 719, 762, 764-\>778, 771-\>764, 779, 803, 805, 813, 815, 819-824, 827-832 |
| src/rememberstack/spine/references.py                                                          |      233 |        6 |       44 |        4 |     96.4% |358-359, 368, 506, 535, 743 |
| src/rememberstack/spine/resolver.py                                                            |      356 |       15 |       96 |       11 |     94.2% |519, 548, 865-868, 876-883, 893-898, 938, 1014, 1055, 1224, 1236, 1241, 1299 |
| src/rememberstack/spine/retrieval\_eligibility.py                                              |       39 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/spine/review.py                                                              |      213 |       14 |       66 |       15 |     89.6% |150, 237-\>258, 314, 369, 410, 451-\>462, 559-567, 634, 636, 703, 707, 725, 738, 767, 1035 |
| src/rememberstack/spine/section\_history.py                                                    |      208 |        4 |       54 |        4 |     96.9% |300, 429, 490, 646 |
| src/rememberstack/spine/section\_index\_backfill.py                                            |       73 |        7 |       10 |        3 |     88.0% |91, 110-116, 133-138, 157 |
| src/rememberstack/spine/selection\_catalog.py                                                  |       60 |        3 |       10 |        3 |     91.4% |216, 225, 228 |
| src/rememberstack/spine/settings.py                                                            |        9 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/spine/storage\_capture\_catalog.py                                           |       79 |        3 |        6 |        3 |     92.9% |296, 308, 343 |
| src/rememberstack/spine/storage\_capture\_guard.py                                             |       75 |        7 |       14 |        7 |     84.3% |294, 296, 305, 307, 324, 331, 380 |
| src/rememberstack/spine/storage\_capture\_view.py                                              |      234 |      156 |       66 |        0 |     26.0% |59-60, 118-128, 137-152, 156-190, 196-211, 215-216, 220-223, 227-239, 245-246, 259-260, 273-418, 423-434, 441-452, 457-467, 487-495, 502-506, 517-529 |
| src/rememberstack/spine/supersession.py                                                        |       13 |        1 |        0 |        0 |     92.3% |        36 |
| src/rememberstack/spine/surface\_cost.py                                                       |      138 |       23 |       12 |        4 |     80.7% |102-103, 140, 164-169, 172-177, 204-209, 213-226, 270-271 |
| src/rememberstack/spine/sync.py                                                                |       32 |        0 |        2 |        1 |     97.1% |   94-\>98 |
| src/rememberstack/spine/tags.py                                                                |      134 |        1 |       24 |        1 |     98.7% |       344 |
| src/rememberstack/spine/work\_ledger.py                                                        |      628 |       40 |      218 |       38 |     90.3% |106, 298, 300, 354, 356, 441, 443, 524, 526, 575, 598, 661, 663, 703, 718-\>733, 728, 745, 747, 812-819, 861, 900-\>902, 928, 1079, 1105, 1118, 1178, 1189, 1207, 1255, 1439, 1451-\>1466, 1677, 1688, 1698, 1898-\>1893, 1997, 2141, 2212, 2351-\>2366 |
| src/rememberstack/surfaces/\_\_init\_\_.py                                                     |       14 |        2 |        0 |        0 |     85.7% |   101-102 |
| src/rememberstack/surfaces/consumption\_skill.py                                               |       42 |        3 |        8 |        2 |     90.0% |35, 67, 86 |
| src/rememberstack/surfaces/cost\_export\_api.py                                                |      112 |       37 |       24 |        1 |     63.2% |121-125, 146-162, 167-192, 201 |
| src/rememberstack/surfaces/direct\_admission.py                                                |      134 |        1 |       46 |        2 |     98.3% |167, 174-\>exit |
| src/rememberstack/surfaces/graph\_queries.py                                                   |      403 |       34 |      132 |       33 |     87.5% |88, 106, 108, 110, 139, 161, 301, 360, 371, 425, 427, 474-475, 488, 491, 500, 534-\>537, 733, 739, 778, 831, 835, 844, 894, 921, 959, 992, 1009, 1111, 1113, 1179, 1193, 1204, 1218, 1220 |
| src/rememberstack/surfaces/http\_api.py                                                        |     1121 |       38 |      256 |       14 |     95.9% |506, 868, 919, 1617-1623, 1684-1685, 1693, 1703-1720, 1793, 1907, 1998-1999, 2194, 2287, 2372-2373, 2428, 2479-\>2483, 2529, 2535-2536, 2753, 2755, 2859, 2893-2894, 2983, 3228, 3320-\>3323, 3338-3339, 3384, 3428-3432 |
| src/rememberstack/surfaces/mcp.py                                                              |      324 |       20 |       58 |        6 |     93.2% |237, 255-256, 292-293, 317-318, 573, 588-589, 604-605, 701, 711-714, 725-728, 744-749, 780 |
| src/rememberstack/surfaces/operation\_executor.py                                              |       57 |        1 |        8 |        1 |     96.9% |       194 |
| src/rememberstack/surfaces/operation\_surface.py                                               |      145 |       15 |       68 |        9 |     86.9% |208, 220, 230, 243-247, 256, 265-266, 283, 289, 292, 294 |
| src/rememberstack/surfaces/query\_engine.py                                                    |     1742 |      150 |      524 |       78 |     88.8% |289, 294-301, 303, 359-360, 590, 602-611, 682-687, 816, 860, 907, 924, 930-\>926, 1002, 1018-1022, 1072, 1076, 1271, 1374-1377, 1424, 1427, 1429, 1443, 1498, 1844, 1858-1860, 1881-1890, 1899, 1926-1927, 1963, 1974, 1993-1995, 2019, 2185, 2203, 2205-2208, 2323, 2426, 2435, 2483, 2510, 2653-2656, 2703-2707, 2804, 2961-2965, 3061, 3125, 3177, 3199-3201, 3239, 3260-\>3262, 3263, 3303, 3325, 3364, 3411, 3497, 3573-\>3575, 3576, 3932-3961, 4022-4052, 4087, 4130, 4214, 4313-4330, 4335-\>4349, 4493, 4495, 4519-4523, 4575, 4677, 4709, 4754, 4773-4780, 4818, 4827, 4852, 4893-\>4895, 4901, 4903, 4911, 4925, 4955, 4997, 5010, 5049, 5051, 5069, 5114, 5249, 5553, 5557, 5890, 5983, 6880 |
| src/rememberstack/surfaces/query\_sandbox/\_\_init\_\_.py                                      |       21 |       14 |        6 |        0 |     25.9% |     50-66 |
| src/rememberstack/surfaces/query\_sandbox/audit.py                                             |       92 |        6 |       14 |        3 |     91.5% |109-\>116, 153-154, 157-158, 203, 207 |
| src/rememberstack/surfaces/query\_sandbox/bridge.py                                            |      302 |       25 |       98 |       15 |     89.0% |223, 231-232, 239, 285, 301, 315, 366, 442, 475, 578, 675, 691, 716, 728-729, 822, 848, 931, 942-947 |
| src/rememberstack/surfaces/query\_sandbox/discovery.py                                         |      106 |        3 |       24 |        3 |     95.4% |117, 179, 227 |
| src/rememberstack/surfaces/query\_sandbox/errors.py                                            |        5 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/examples.py                                          |       67 |        1 |        6 |        1 |     97.3% |       474 |
| src/rememberstack/surfaces/query\_sandbox/executor.py                                          |      413 |       32 |      138 |       24 |     89.5% |179, 218-219, 232, 235-236, 241, 249, 283-284, 289, 295, 302, 316-321, 430, 436, 447, 449, 451, 454-456, 471, 632, 652, 676-681, 824, 857-\>exit, 1014, 1024-1025 |
| src/rememberstack/surfaces/query\_sandbox/grammar.py                                           |      658 |       53 |      254 |       33 |     89.3% |248, 252, 257, 391, 416, 464, 568-\>567, 592, 609-610, 613-622, 645, 728, 734, 786, 790-791, 798, 808, 906, 912-921, 935-938, 944-\>941, 988-\>986, 1059-\>1061, 1079, 1103-\>1107, 1123-1124, 1127, 1153-\>1151, 1160, 1208, 1255-\>1261, 1291, 1297-1303, 1309-1310, 1314-1317, 1366, 1420 |
| src/rememberstack/surfaces/query\_sandbox/layers.py                                            |       38 |        3 |       14 |        3 |     88.5% |101, 105-\>110, 108-109, 110-\>99 |
| src/rememberstack/surfaces/query\_sandbox/limits.py                                            |       23 |        0 |        6 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/nomination.py                                        |      286 |       24 |       98 |       15 |     89.3% |205-206, 211, 292, 496-497, 561, 563, 565, 679-685, 691, 708-709, 746, 768-769, 777, 809-810, 833-\>835, 856, 883 |
| src/rememberstack/surfaces/query\_sandbox/open\_query.py                                       |       63 |        3 |       10 |        2 |     93.2% |75, 150, 210 |
| src/rememberstack/surfaces/query\_sandbox/result.py                                            |       70 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/surfaces/query\_sandbox/saved\_queries.py                                    |      585 |       63 |      240 |       55 |     85.0% |205, 223, 286, 447, 497, 503, 508, 545, 590, 601, 609, 649, 737, 803, 825, 875-\>885, 943, 964, 1048, 1078, 1101, 1274, 1360, 1547-\>1549, 1662, 1667, 1751, 1919, 1925, 1945, 1958, 1963, 1972-1983, 1990, 2000, 2006, 2016, 2023, 2040, 2046-2051, 2057, 2078, 2080, 2083, 2103, 2153, 2158, 2175-2180, 2183, 2187, 2191, 2201, 2236, 2253-\>2257, 2268, 2296-2298 |
| src/rememberstack/surfaces/route\_scope.py                                                     |       25 |        0 |       14 |        0 |    100.0% |           |
| src/rememberstack/workers/\_\_init\_\_.py                                                      |       77 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/workers/base.py                                                              |      312 |       14 |       86 |        8 |     94.5% |88, 92, 99, 102-\>104, 359-369, 371-380, 402, 529, 602-\>612, 614, 759, 893-895 |
| src/rememberstack/workers/corpus\_export.py                                                    |       74 |        0 |       20 |        0 |    100.0% |           |
| src/rememberstack/workers/corpus\_publication.py                                               |      257 |       15 |       98 |       13 |     92.1% |92, 116, 203-\>199, 230, 241-242, 257, 326, 328, 388, 394-\>exit, 399, 412-\>414, 471, 473-474, 480-481, 503-\>507 |
| src/rememberstack/workers/e0.py                                                                |     1004 |       65 |      288 |       43 |     91.3% |308, 434, 451-\>461, 477, 541, 562, 602, 931, 990, 995, 1013-1025, 1121, 1126, 1138-\>1147, 1162, 1172-\>1176, 1178-1181, 1370, 1375-1379, 1438-1442, 1644, 1650, 1667, 1674, 1678-\>1680, 1682, 1687, 1706-1707, 1722-1723, 2089, 2290, 2292-2306, 2380, 2485-\>2484, 2491, 2501, 2618, 2662-2663, 2704, 2769, 2851, 2886, 2947, 2965, 2980, 3001-3003, 3033-3034, 3039, 3041, 3091-\>3096, 3097, 3104, 3112 |
| src/rememberstack/workers/e0\_crossref.py                                                      |       21 |        1 |        2 |        1 |     91.3% |        37 |
| src/rememberstack/workers/e0\_summary.py                                                       |      413 |       47 |      126 |       22 |     85.3% |358-359, 361-365, 432, 489, 510, 528, 537, 559, 561-563, 577-578, 583, 594, 616-620, 639-643, 658, 679, 690-694, 698-727, 759, 771, 778-779, 960, 971, 982, 999, 1011-1021 |
| src/rememberstack/workers/e1.py                                                                |      339 |       34 |      104 |       18 |     85.6% |303, 399, 425, 431-\>426, 433-436, 458-467, 537, 559, 585, 609-613, 627, 632, 666, 668, 695-\>697, 697-\>exit, 737-759, 806-809, 1102 |
| src/rememberstack/workers/e2.py                                                                |      619 |       41 |      226 |       31 |     90.8% |489, 501, 640, 660, 691, 705-708, 725, 743, 880-887, 1114, 1190, 1203, 1212, 1324, 1460-\>1462, 1540-\>1539, 1553-\>1557, 1575, 1617, 1737-1738, 1739-\>1771, 1741-\>1771, 1745, 1750, 1764, 1766-\>1771, 1899, 1918, 1994, 2047, 2061, 2074, 2107-2110, 2149-2151, 2242, 2279 |
| src/rememberstack/workers/e3.py                                                                |      277 |       19 |       78 |       13 |     90.4% |231, 246, 260, 288, 349, 406, 444, 486-502, 577, 612, 623, 627, 716, 731-\>750 |
| src/rememberstack/workers/extraction\_references.py                                            |       96 |        7 |       30 |        6 |     89.7% |72-73, 97, 207, 242, 258, 260 |
| src/rememberstack/workers/fact\_window\_review.py                                              |       55 |        3 |       10 |        3 |     90.8% |65, 72, 178 |
| src/rememberstack/workers/forget.py                                                            |      178 |        6 |       38 |        3 |     95.8% |236-\>248, 324, 326, 406-407, 503-504 |
| src/rememberstack/workers/identity\_convergence.py                                             |       14 |        0 |        2 |        1 |     93.8% |   32-\>34 |
| src/rememberstack/workers/knowledge\_authored.py                                               |       77 |        5 |       16 |        3 |     91.4% |55, 109, 117, 128-129 |
| src/rememberstack/workers/knowledge\_driver.py                                                 |      331 |       55 |       94 |       11 |     79.3% |177-180, 249, 336-347, 584-600, 604, 680-700, 714, 718, 722, 730-736, 743-761, 785, 788-789, 791, 794-795, 823 |
| src/rememberstack/workers/knowledge\_fact\_sheet.py                                            |       41 |        2 |        2 |        1 |     93.0% |    31, 57 |
| src/rememberstack/workers/knowledge\_planner.py                                                |      136 |       13 |       20 |        7 |     87.2% |74, 108, 176, 199, 207, 209, 214, 243-251, 274-275 |
| src/rememberstack/workers/knowledge\_writer.py                                                 |      157 |       12 |       22 |       11 |     87.2% |81, 101, 147, 181, 198, 203, 205, 308, 345, 351, 353, 374 |
| src/rememberstack/workers/lane\_checkpoints.py                                                 |       25 |        2 |        0 |        0 |     92.0% |     48-49 |
| src/rememberstack/workers/operations.py                                                        |       14 |        0 |        0 |        0 |    100.0% |           |
| src/rememberstack/workers/p1.py                                                                |      135 |        4 |       32 |        6 |     94.0% |185, 192, 200, 263-\>243, 277-\>290, 409 |
| src/rememberstack/workers/provenance.py                                                        |       24 |        3 |        4 |        2 |     82.1% |34-\>41, 37, 43-44 |
| src/rememberstack/workers/reconcile.py                                                         |      358 |       23 |       96 |       20 |     90.5% |122-\>127, 182, 275-276, 283, 341, 349, 358-361, 397-398, 407, 439, 476, 483, 510-511, 517, 554, 559, 593-\>585, 595, 639-\>643, 656, 850-\>854, 1330, 1353 |
| src/rememberstack/workers/section\_orientation.py                                              |       48 |        4 |       18 |        4 |     87.9% |46, 83, 95, 97 |
| src/rememberstack/workers/sync.py                                                              |       84 |        0 |       18 |        0 |    100.0% |           |
| **TOTAL**                                                                                      | **53614** | **3954** | **14186** | **2044** | **90.2%** |           |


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
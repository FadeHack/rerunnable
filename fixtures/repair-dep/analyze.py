from tabulate import tabulate

from repair_dep import mean

print(tabulate([["mean", mean([1.0, 2.0, 3.0])]]))

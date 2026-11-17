from tabulate import tabulate

from repair_pin import mean

print(tabulate([["mean", mean([1.0, 2.0, 3.0])]]))

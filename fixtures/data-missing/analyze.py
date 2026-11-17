import csv

from data_missing import mean

with open("data/input.csv") as f:
    xs = [float(row["x"]) for row in csv.DictReader(f)]
print(mean(xs))

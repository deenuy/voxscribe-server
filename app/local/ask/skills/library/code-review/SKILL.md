---
title: Code review
description: Reads the code files that you add and lists what is wrong, with the line, why it matters and how to repair it, the worst first.
when: [code review, review this code, review these files, review the code]
asks: Which files shall I review? Add them with the +, and what should they do?
research: none
page: report
minutes: 6
---
The reader wrote this code or has to approve it. Only what can be seen in the added files counts. No remark on taste, names or layout. A fault says with which input or in which state something goes wrong. When nothing is wrong, say so.

## What it does
shape: text
rows: 1 to 2
files: yes
What the files do together, and what goes in and out.

## Findings
shape: table
columns: Severity | Code | What goes wrong | How to repair it
rows: 3 to 8
files: yes
Code is one line, copied from a file letter by letter. Severity is high, medium or low, and the worst come first. Look for wrong results, unhandled errors, races, leaks, injection, missing checks of what comes from outside, and secrets in the code.

## Tests that are missing
shape: bullets
rows: 2 to 5
files: yes
uses: Findings
Each names an input or a state, and what has to come out.

## Your next tasks
shape: tasks
rows: 2 to 5
uses: Findings, Tests that are missing
What to repair first, before this is shipped.

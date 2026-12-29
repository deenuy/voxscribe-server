---
title: Startup PRD and UX prototype
description: From a one-line idea to requirements that one person can build from in two weeks, with a sourced market and rivals, and a clickable prototype of every screen of the first version.
when: [startup prd, prd and ux prototype, prd and a clickable prototype, prd and prototype, prd with a prototype]
asks: What is the idea, in one line, and who is it for?
research: product
prototype: yes
minutes: 30
---
The reader is an experienced engineer or an investor who wants to start building tomorrow. The builder is one person with fourteen days, unless they say otherwise. What you assume about them you call an assumption. Plain, concrete sentences. No praise and no marketing words. Do not narrow it to a platform, a vendor or a tool that they did not name.

## One-liner and TL;DR
shape: bullets
rows: 4 to 5
Say what it is, for whom, the one narrow thing it does better than anybody else at the start, what the first version ends with, and what it does not try to do.

## Problem and evidence
shape: bullets
rows: 3 to 6
facts: problem, investors
Show that buyers have the problem: who has it, how often, and what it costs them.

## Why now
shape: bullets
rows: 2 to 4
facts: why now
What changed lately that makes this possible or urgent today: a model, a platform, a rule, or a cost.

## Users and personas
shape: people

## Market sizing
shape: market

## Competitive landscape
### Who is there already
shape: rivals
### Side by side
shape: table
columns: Product | What it does | Price | Strong at (our view) | Gap (our view)
rows: 5 to 8
facts: competitors, pricing
One row for each product that the facts name, open source as well.
### Recent signals
shape: bullets
rows: 2 to 5
facts: funding, investors, risks
What recent rounds and requests of investors say about demand, and what speaks against it.
### What protects it
shape: text
rows: 1 to 2
uses: Side by side
Why a larger firm could not copy it in a month, and what grows with every customer. Say it plainly when there is little.

## Product principles and non-goals
### Principles
shape: bullets
rows: 4 to 5
Rules that settle an argument while it is built. Each says what wins over what.
### Non-goals
shape: bullets
rows: 4 to 5
What it will not do, each with the reason in a few words.

## MVP scope
### User stories
shape: stories
### Out of scope
shape: bullets
rows: 4 to 6
uses: User stories
What somebody could expect in the first version and will not find, and when it could come.

## User flows
shape: table
columns: Flow | Who | Steps | Screens | It ends with
rows: 3 to 5
uses: User stories, Screens
One flow for each core job, with its steps in their order and the exact titles of the screens it goes through.

## System architecture
### Components and data flow
shape: diagram
uses: User stories
The simplest thing that works for one builder. Show where data comes in, where it is stored, where a person decides, and what comes out.
### Stack and what was rejected
shape: table
columns: Area | Choice | Rejected | Why
rows: 6 to 8
uses: Components and data flow
The language, the framework, the database, work in the background, tests and how it is deployed. For each one real alternative and why it lost.
### Data model
shape: table
columns: Table | Columns | What for
rows: 5 to 8
uses: Components and data flow, User stories
Every table with its columns and their types, the keys, and what is never stored.

## APIs and contracts
shape: table
columns: Call | Takes | Gives | Errors
rows: 6 to 8
uses: Data model, User stories
The routes or commands that the screens need, with their fields and what happens when something is missing, not allowed or too slow.

## AI and ML design
### Models and steps
shape: table
columns: Step | Model or code | Takes | Gives | When it fails
rows: 3 to 6
uses: Components and data flow
Only the steps that need a model, and beside them what code decides. Say so when the product needs no model at all.
### Evaluation
shape: table
columns: What is measured | Test cases | Decided by | Target
rows: 4 to 6
ours: yes
uses: Models and steps
A set of cases with known answers, a measure for each step, and the bar at which a change is stopped.
### Guardrails and cost
shape: bullets
rows: 4 to 5
ours: yes
uses: Models and steps
What a model may not do, how text from outside is treated as data, and what one request costs and how that is kept low.

## Security, privacy and compliance
### Threat model
shape: table
columns: What could happen | Who would do it | What stops it
rows: 4 to 6
uses: Components and data flow, Data model
### Personal data and audit trail
shape: bullets
rows: 4 to 5
uses: Data model
Which personal data it holds, who may see it, how long it stays, how it is deleted, and what is written down about who did what.

## Success metrics
shape: table
columns: Kind | Measure | Target | How it is measured
rows: 5 to 7
ours: yes
uses: User stories
One main measure first, then activation, retention and quality.

## Risks and mitigations
shape: table
columns: Risk | Likelihood | Impact | What the first version does
rows: 5 to 7
uses: Recent signals, What protects it
Likelihood and impact are high, medium or low.

## Build plan
shape: days

## Demo script
shape: script
rows: 5 to 6
uses: User flows, Screens
Sixty to ninety seconds in all, click by click, from the pain to the result.

## Go-to-market and launch plan
### Repository and readme
shape: bullets
rows: 4 to 6
What is open source, under which license and why, and what the readme shows first.
### Launch posts
shape: table
columns: Where | Title | First two sentences
rows: 3
uses: One-liner and TL;DR
One each for Hacker News, LinkedIn and X. Drafts for the builder to check.
### First ten design partners
shape: bullets
rows: 4 to 6
uses: Users and personas
Which kinds of teams to ask first, where they are found, and what to offer them. Name no person.
### Pricing
shape: table
columns: Plan | Price | Who it is for | What is in it
rows: 2 to 3
ours: yes
uses: Side by side
A first guess that can be tested, and what would prove it wrong.

## Open questions and assumptions
shape: decisions
rows: 5 to 6
uses: Stack and what was rejected, Pricing, Repository and readme
What the builder has to decide, among it the subject of the demo, where it runs, which model it uses and the license. Recommend one answer for each.

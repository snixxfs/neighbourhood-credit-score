# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

delegated: plain HTML/CSS/JS with no build step, served as static files by the existing FastAPI backend (`backend/server.py`). Chosen because it ships and deploys with one process and the UI is a single screen.

## Users

First-time homebuyers in Indian metros who have already shortlisted 3-5 localities and are deciding between them, mostly on a phone, often between site visits. They do not trust broker pitches and lack neighbourhood-quality data (floods, air, water tankers, power cuts, commute).

## Product Purpose

Turn scattered public data into one 300-900 "Neighbourhood Credit Score" per location, with the evidence behind it. Success for one visit: the buyer scores several shortlisted localities and can see side by side which one is safest to live in, and why.

## Positioning

Scores come from measured satellite and open data, not listings or reviews: 40 years of Landsat surface-water history (JRC GSW), wet- vs dry-season Sentinel-2 scene classification, Copernicus CAMS air quality, ERA5 rainfall and evapotranspiration, NASA VIIRS night lights, OpenStreetMap infrastructure and OSRM routing. Every number shown traces to a named public source.

## Operating Context

Used during house-hunting: on the move, on mobile data, comparing places a broker just showed. Lookups take 20-60 s because data is fetched live from public servers.

## Capabilities and Constraints

- Five factors and weights: flood 25%, air 25%, water security 20%, power reliability 15%, commute & access 15%.
- Water-tanker dependence and power cuts have no open dataset; they are proxies and must be labelled as such.
- Public sources (especially Overpass) can be slow or down; the score degrades to "partial" with rebalanced weights and must say so.
- No accounts, no payments. Comparison state may live in the browser only.

## Evidence on Hand

Live API output only. No testimonials, customers, partnerships or accuracy benchmarks exist; none may be invented.

## Product Principles

1. Show the evidence, not just the number: every score explains itself.
2. Honest about uncertainty: proxies, partial data and cloud-blocked imagery are labelled, never hidden.
3. Built for comparison: one locality is a data point, a shortlist is a decision.
4. Fast to read on a phone: the verdict is legible in seconds, depth is one tap away.

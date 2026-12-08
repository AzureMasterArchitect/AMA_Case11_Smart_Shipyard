# Case Study 11

## Agentic Smart-Shipyard Production Planning for an Asian Shipbuilder

|  |  |  |  |
|---|---|---|---|
| **Industry** | Shipbuilding (LNG & Eco Vessels) | **Customer Profile** | Major shipbuilder, multi-year backlog |
| **Operating Region** | Asia-Pacific yards; global owners | **Data Residency & Sovereignty** | Vessel design and client data confined to per-client enclaves; subcontractor data exchange limited to work-package fields; yard workforce data stays in-country. |

### Business Challenge

A shipbuilder holds a multi-year backlog of LNG carriers and alternative-fuel vessels, but yard throughput is capped by welder shortages, subcontractor coordination and block-assembly sequencing that planners rework nightly by hand. Design changes ripple through thousands of activities, dock schedules and 200 subcontractors; late-delivery penalties are priced per hull, and dock slots are sold out for years — every recovered week is pure margin.

### Transformation Objective

Deploy production-planning agents that maintain a living yard schedule across docks, blocks and subcontractors, negotiate work-package timing with subcontractor agents, replan around design changes and weather, sequence welding and painting within skill and safety constraints, and give the control tower ranked options — with planners committing all schedule changes.

### Agentic Architecture Brief

| Agent | Owns end-to-end | Autonomy level |
|---|---|---|
| **Yard Schedule Agent** | Maintains block/dock/quay schedule; detects conflicts | L2 – recommend, planners commit |
| **Subcontractor Negotiation Agent** | Agrees work-package windows with 200 subcontractor agents (A2A) | L3 – acts within contract terms |
| **Design-Change Impact Agent** | Propagates change orders through affected activities | L4 – autonomous impact analysis |
| **Skill & Safety Sequencing Agent** | Sequences hot work and certifications | L3 – acts within safety rules, safety team gates |
| **Delivery Risk Agent** | Forecasts milestone risk per hull; proposes recovery | L2 – recommend |

**Orchestration:** Control-tower orchestrator over the yard's MES and 4D planning systems; subcontractor agents connect through a work-package protocol; safety-critical permits remain human-issued.

**Governance, safety and evaluation:** Named human accountability for safety; subcontractor fair-dealing; class-society evidence integrity; auditable schedule history.

### Expected Outcomes

Dock schedule adherence up 10 points, subcontractor idle/overtime cost down 15%, design-change replanning from days to hours, and on-time delivery protected across the backlog.

### Why Now (2026–2028)

Asian yards hold record multi-year backlogs of high-complexity vessels while skilled-trade shortages persist — through 2028 the winner is whoever converts the same docks and the same welders into more delivered hulls.

### Business Case

***With docks sold out for years, one recovered week of dock time per hull is worth more than the entire planning organisation's annual cost.***

Value at stake: the backlog exceeds USD 30 billion; late-delivery penalties and lost dock slots make each week of slippage worth USD 5–10 million per hull, while 15% lower subcontractor friction on USD 1.5 billion of annual subcontract spend saves over USD 200 million. Cost of inaction: welder shortages are structural, alternative-fuel vessel complexity is rising, and rival yards are investing in smart-yard programmes now. Executive sponsor: Head of Shipyard Operations. Success measures: dock adherence, subcontractor cost variance, change-order cycle time, delivery performance.

---

*Asia AMA FY27 · Agentic Case Study Compendium · Page 15*

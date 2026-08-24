                        Job description
                              │
                              ▼
                    ┌──────────────────┐
                    │ LLM criteria     │
                    │ extraction       │
                    └────────┬─────────┘
                             │
                   Structured requirements
                             │
            ┌────────────────▼────────────────┐
            │                                 │
            ▼                                 ▼
   Hard requirements                 Semantic requirements
   ─────────────────                 ─────────────────────
   years >= 4                       "distributed systems"
   location = X                     "fintech experience"
   authorization                    similar skills
   certifications
            │                                 │
            ▼                                 ▼
    Parameterized Neo4j              Vector / hybrid 
       graph tool                             graph retrieval
            |                                   |
            ▼                                   ▼
         score(rank)                       score (rank)
            │                                 │
            └─────────────┬───────────────────┘
                          ▼
                   Candidate pool (filtered based-on aggregated rank threshold.)
                          │
                          ▼
                 deterministic scoring 
                          │
                          ▼
                  LLM explanation
                          │
                          ▼
               Recruiter / human review 




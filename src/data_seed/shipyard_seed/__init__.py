"""Data seeding job (component C23, Specification/08-infrastructure.md §3.11).

The job runs in the tower or the enclave Container Apps environment. Cosmos DB, Azure SQL and the enclave storage
admit only managed identities of the subscription through their network security perimeters (SEC-10), so the job
seeds them with its own identity. ``python -m shipyard_seed`` runs the steps of ``SEED_TARGET``.
"""

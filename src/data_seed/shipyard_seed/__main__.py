"""``python -m shipyard_seed``: run the seeding steps of ``SEED_TARGET`` (``tower`` or ``enclave``)."""

import sys

from shipyard_seed.job import main

sys.exit(main())

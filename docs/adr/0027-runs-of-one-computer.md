# 27. Runs belong to one computer

Date: 2026-12-24. Status: accepted.

## Context

One SQLite file holds a run, as [record 11](0011-saved-state.md) says. It lay in the folder of the runs, which for a profile is a part of the profile. People copy a profile, keep it in git and give it to others. Its runs are what Teruji did on one computer.

## Decision

The SQLite file lies in `~/.local/share/teruji/runs`, in a folder with a random number as its name. Only this user can open it. The folder of the runs holds the number, and also the copies of the code, the evidence and the reports.

Teruji uses a folder of runs only if it made that folder itself. It stops at any other folder that is not empty, says so and changes nothing. A folder that is renamed or moved keeps its runs. A copy of it does not get them.

## Consequences

Nobody goes on with a run on another computer. The report is a file in the folder of the run, so everyone can read it there.

An agent that works in a sandbox needs one more folder. Without it, Teruji names that folder and stops.

The database stays when a person deletes a profile.

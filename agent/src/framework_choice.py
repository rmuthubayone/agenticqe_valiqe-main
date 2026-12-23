"""
The one sentence a build, publish or run says when the project has no framework chosen (no framework is a default).

Read by the build's command line (framework_publisher.NO_FRAMEWORK, run_stage) and by the portal's build and run
(qeip/commands.py loads this file), so a person is told the same wherever the build was started.
"""

NO_FRAMEWORK = ("No framework is chosen for this project: choose the project's framework in its Frameworks settings "
                "(a build started by hand: --framework APP --framework-targets <its framework>). VALIQE writes the "
                "tests in the chosen framework only.")

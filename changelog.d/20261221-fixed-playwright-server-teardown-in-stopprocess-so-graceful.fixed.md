Fixed Playwright server teardown in stopProcess() so graceful SIGINT gets a 15s window and forced SIGKILL also terminates detached descendant process groups.

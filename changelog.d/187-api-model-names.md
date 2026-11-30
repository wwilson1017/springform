### Changed

- A backend test now fails when two API models share a class name anywhere (core, built-in apps
  or a fork's apps), naming both modules. Six such models were renamed, so the generated types
  carry no `backend__…` names. Routes and fields are unchanged.

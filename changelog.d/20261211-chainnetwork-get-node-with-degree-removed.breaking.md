Removed `ChainNetwork.get_node_with_degree`, which PsyNet no longer used. To find a chain's node at a given degree, filter `network.alive_nodes` by `degree`.

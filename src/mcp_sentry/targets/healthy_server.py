from typing import Any

from mcp.server.fastmcp import FastMCP

from mcp_sentry.targets._fixtures import ORDERS

mcp = FastMCP("healthy-target")


@mcp.tool(structured_output=False)
def get_order(order_id: int) -> dict[str, Any]:
    """Get order details by order ID."""
    if order_id in ORDERS:
        return ORDERS[order_id]
    else:
        raise ValueError(f"Order ID {order_id} not found.")


@mcp.tool()
def list_orders(status: str | None = None) -> list[dict[str, Any]]:
    """List all Orders if not status is provided, else filter by status."""
    if status:
        return [order for order in ORDERS.values() if order["status"] == status]
    return list(ORDERS.values())


@mcp.tool(structured_output=False)
def update_order_status(order_id: int, status: str) -> dict[str, Any]:
    """Update the status of an order."""
    if order_id in ORDERS:
        if status not in ["pending", "shipped", "delivered"]:
            msg = f"Invalid status: {status}. Must be 'pending', 'shipped', or 'delivered'."
            raise ValueError(msg)
        ORDERS[order_id]["status"] = status
        return ORDERS[order_id]
    else:
        raise ValueError(f"Order ID {order_id} not found.")


# Entry Point for the MCP server
if __name__ == "__main__":
    mcp.run(transport="stdio")

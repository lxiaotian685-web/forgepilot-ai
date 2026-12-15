import { Button } from "@fluentui/react-components";
export default function MyTasks({ session, orders, navigate }) {
  const managing = ["manager", "admin", "owner"].includes(session.role);
  const tasks = orders.filter(order => !order.archivedAt && (managing ? order.status === "待验收" : order.ownerId === session.user?.id && !["已完成", "已取消"].includes(order.status)));
  return <section className="panel"><div className="panel-title"><h2>{managing ? "等待主管验收" : "我的待办工单"}</h2><Button onClick={() => navigate("orders")}>进入维护工单</Button></div>{tasks.length ? tasks.slice(0, 5).map(order => <p key={order.id}><strong>{order.title}</strong> · {order.deviceId} · {order.status}</p>) : <p>当前没有对应待办。</p>}</section>;
}

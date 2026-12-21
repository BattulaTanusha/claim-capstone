import { Link } from "react-router-dom";
import { RoutePage } from "./RoutePage";

export default function NotFoundPage() {
  return (
    <RoutePage
      description="The page you requested does not exist."
      title="Page not found"
    >
      <Link className="font-semibold text-atlas-primary hover:underline" to="/">
        Return to overview
      </Link>
    </RoutePage>
  );
}
